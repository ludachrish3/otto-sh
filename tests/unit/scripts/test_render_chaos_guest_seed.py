"""Unit guards for the chaos guest seed/wrapper/unit renderer."""

import json
import re
import shlex
import subprocess
import sys

import pytest
import yaml

from scripts.render_chaos_guest_seed import (
    ACCELS,
    ARCHES,
    CHAOS_GUEST,
    GUESTS,
    IMAGE_KERNEL_RELEASE,
    IMAGES,
    ISO_NAME,
    console_log,
    data_nic,
    facts_line,
    guest_named,
    guest_nics,
    guest_on,
    headers_pins,
    hold_of,
    hold_script_text,
    hold_unit_text,
    image_pin,
    machine_args,
    main,
    overlay_name,
    qemu_argv,
    qemu_binary,
    reboot_target_override_text,
    render_meta_data,
    render_network_config,
    render_unit,
    render_user_data,
    render_wrapper,
)
from tests._fixtures.paths import CHECKOUT_ROOT


def test_the_identity_matches_the_spec():
    g = CHAOS_GUEST
    assert (g.element, g.host_id, g.hop, g.lab, g.unit) == (
        "ubu2404",
        "ubu2404-qemu",
        "test4",
        "chaos",
        "chaos-qemu-ubu2404.service",
    )
    assert (g.mgmt.netdev, g.mgmt.tap, g.mgmt.guest_ip, g.mgmt.host_ip, g.mgmt.subnet) == (
        "eth1",
        "ubeth-mgmt",
        "203.0.113.1",
        "203.0.113.2",
        "203.0.113.0/30",
    )
    assert (
        data_nic(g).netdev,
        data_nic(g).tap,
        data_nic(g).guest_ip,
        data_nic(g).host_ip,
        data_nic(g).subnet,
    ) == (
        "eth2",
        "ubeth-data",
        "203.0.113.5",
        "203.0.113.6",
        "203.0.113.4/30",
    )
    assert g.nat.netdev == "eth0"
    assert g.nat.tap is None
    assert g.nat.guest_ip is None
    macs = (g.nat.mac, g.mgmt.mac, data_nic(g).mac)
    assert len(set(macs)) == 3
    assert all(m.startswith("52:54:00:") for m in macs)
    assert [(u.login, u.password, u.sudo) for u in g.users] == [
        ("vagrant", "vagrant", True),
        ("test", "Password1", False),
    ]
    assert (
        g.memory_mb,
        g.cpus,
        g.disk_gb,
        hold_of(g).timeout_stop_s,
        hold_of(g).reboot_job_timeout_s,
    ) == (
        1024,
        2,
        4,
        600,
        90,
    )
    assert (g.home, g.wrapper) == (
        "/home/vagrant/chaos-guest",
        "/home/vagrant/run-chaos-qemu-ubu2404.sh",
    )


def test_the_slash_30s_live_in_test_net_3_and_collide_with_no_other_bed():
    # TEST-NET-1 (192.0.2.0/24) is the Zephyr bed, TEST-NET-2 (198.51.100.0/24) the BusyBox bed
    for nic in (n for g in GUESTS.values() for n in guest_nics(g)):
        assert nic.guest_ip.startswith("203.0.113.")
        assert nic.host_ip.startswith("203.0.113.")
        g, h = int(nic.guest_ip.rsplit(".", 1)[1]), int(nic.host_ip.rsplit(".", 1)[1])
        assert g % 4 == 1
        assert h == g + 1


def test_user_data_is_cloud_config_with_both_users_and_password_ssh():
    text = render_user_data()
    assert text.startswith("#cloud-config\n")
    cfg = yaml.safe_load(text)
    assert cfg["hostname"] == "ubu2404"
    assert cfg["ssh_pwauth"] is True
    by_login = {u["name"]: u for u in cfg["users"]}
    assert by_login["vagrant"]["sudo"] == "ALL=(ALL) NOPASSWD:ALL"
    assert "sudo" not in by_login["test"]
    assert by_login["test"]["plain_text_passwd"] == "Password1"
    assert by_login["test"]["lock_passwd"] is False
    assert cfg["packages"] == ["socat", "netcat-openbsd", "netcat-traditional", "ncat", "net-tools"]


def test_user_data_writes_the_hold_unit_its_script_and_the_reboot_target_override():
    cfg = yaml.safe_load(render_user_data())
    paths = {f["path"]: f for f in cfg["write_files"]}
    assert paths["/etc/systemd/system/chaos-shutdown-hold.service"]["content"] == hold_unit_text()
    assert paths["/usr/local/sbin/chaos-shutdown-hold"]["permissions"] == "0755"
    assert paths["/usr/local/sbin/chaos-shutdown-hold"]["content"] == hold_script_text()
    override = paths["/etc/systemd/system/reboot.target.d/otto.conf"]
    assert override["content"] == reboot_target_override_text()
    assert cfg["runcmd"] == [
        "systemctl daemon-reload",
        "systemctl enable --now chaos-shutdown-hold.service",
    ]


def test_the_hold_unit_stops_before_sshd_and_user_sessions():
    unit = hold_unit_text()
    after = next(ln for ln in unit.splitlines() if ln.startswith("After="))
    assert set(after.removeprefix("After=").split()) == {
        "systemd-user-sessions.service",
        "ssh.service",
        "ssh.socket",
    }
    for needle in (
        "Type=oneshot",
        "RemainAfterExit=yes",
        "TimeoutStopSec=600",
        "ExecStop=/usr/local/sbin/chaos-shutdown-hold",
        # 1777: a login creates and removes its own hold; the bed reap removes a leftover.
        "ExecStart=/usr/bin/install -d -m 1777 /run/chaos",
    ):
        assert needle in unit
    assert "/run/chaos/shutdown_hold" in hold_script_text()
    assert hold_script_text().rstrip().endswith("exit 0")


def test_the_reboot_target_override_mirrors_the_lab_vms():
    expected = "[Unit]\nJobTimeoutSec=90\nJobTimeoutAction=reboot-force\n"
    assert reboot_target_override_text() == expected


def test_network_config_matches_each_nic_by_mac_and_names_it_with_no_gateway_on_the_taps():
    net = yaml.safe_load(render_network_config())
    eths = net["ethernets"]
    g = CHAOS_GUEST
    assert net["version"] == 2
    assert list(eths) == ["eth0", "eth1", "eth2"]
    assert eths["eth0"] == {"match": {"macaddress": g.nat.mac}, "set-name": "eth0", "dhcp4": True}
    assert eths["eth1"] == {
        "match": {"macaddress": g.mgmt.mac},
        "set-name": "eth1",
        "addresses": ["203.0.113.1/30"],
    }
    assert eths["eth2"] == {
        "match": {"macaddress": data_nic(g).mac},
        "set-name": "eth2",
        "addresses": ["203.0.113.5/30"],
    }


def test_meta_data_pins_the_instance_id_so_cloud_init_runs_once():
    expected = f"instance-id: {CHAOS_GUEST.instance_id}\nlocal-hostname: ubu2404\n"
    assert render_meta_data() == expected


def test_image_pins_cover_both_arches_from_one_dated_release():
    pins = {p.arch: p for p in IMAGES}
    assert set(pins) == set(ARCHES) == {"arm64", "amd64"}
    for p in pins.values():
        assert len(p.sha256) == 64
        base = "https://cloud-images.ubuntu.com/releases/noble"
        assert p.url == f"{base}/release-{p.release}/{p.filename}"
        assert p.filename == f"ubuntu-24.04-server-cloudimg-{p.arch}.img"
    assert len({p.release for p in pins.values()}) == 1


@pytest.mark.parametrize("arch", ARCHES)
def test_the_qemu_command_has_three_nics_in_order_no_no_reboot_and_no_variable_store(arch):
    argv = qemu_argv(arch)
    g = CHAOS_GUEST
    nics = [a for i, a in enumerate(argv) if i and argv[i - 1] == "-nic"]
    assert [n.split(",")[0] for n in nics] == ["user", "tap", "tap"]
    assert f"ifname={g.mgmt.tap},mac={g.mgmt.mac}" in nics[1]
    assert f"ifname={data_nic(g).tap},mac={data_nic(g).mac}" in nics[2]
    assert f"mac={g.nat.mac}" in nics[0]
    assert "-no-reboot" not in argv
    assert argv[argv.index("-m") + 1] == str(g.memory_mb)
    assert argv[argv.index("-smp") + 1] == str(g.cpus)
    pflash = [a for a in argv if a.startswith("if=pflash")]
    assert not any("VARS" in a for a in argv)
    if arch == "arm64":
        assert argv[0] == "qemu-system-aarch64"
        assert pflash == ["if=pflash,format=raw,readonly=on,file=/usr/share/AAVMF/AAVMF_CODE.fd"]
    else:
        assert argv[0] == "qemu-system-x86_64"
        assert pflash == []
    joined = " ".join(argv)
    assert f"file={g.home}/ubu2404.qcow2" in joined
    assert f"file={g.home}/seed.iso" in joined


@pytest.mark.parametrize("arch", ARCHES)
def test_the_wrapper_execs_exactly_the_qemu_command(arch):
    text = render_wrapper(arch)
    exec_line = next(ln for ln in text.splitlines() if ln.startswith("exec "))
    assert shlex.split(exec_line)[1:] == qemu_argv(arch)
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    comments = [ln for ln in text.splitlines() if ln.startswith("#")]
    assert any("-no-reboot" in c for c in comments)  # explained in the header, absent from the cmd


def test_the_unit_creates_and_tears_down_both_taps_and_always_restarts():
    unit = render_unit()
    g = CHAOS_GUEST
    pre = [ln for ln in unit.splitlines() if ln.startswith("ExecStartPre=")]
    post = [ln for ln in unit.splitlines() if ln.startswith("ExecStopPost=")]
    for nic in guest_nics(g):
        assert [
            ln
            for ln in pre
            if f"ip tuntap add {nic.tap} mode tap user vagrant" in ln
            and f"ip addr add {nic.host_ip}/30 dev {nic.tap}" in ln
        ]
    assert len(pre) == 2
    assert len(post) == 2
    assert all("ip tuntap del" in ln for ln in post)
    assert f"ExecStart={g.wrapper}" in unit
    assert "Restart=always" in unit
    assert "User=vagrant" in unit


def test_main_writes_the_three_seed_files(tmp_path):
    assert main(["--dest", str(tmp_path)]) == 0
    assert {p.name for p in tmp_path.iterdir()} == {"user-data", "meta-data", "network-config"}
    assert (tmp_path / "user-data").read_text() == render_user_data()


def test_main_prints_each_artifact(capsys):
    assert main(["--image-pin", "arm64"]) == 0
    pin = image_pin("arm64")
    assert capsys.readouterr().out.split() == [pin.url, pin.sha256, pin.filename]
    assert main(["--wrapper", "amd64"]) == 0
    assert capsys.readouterr().out == render_wrapper("amd64")
    assert main(["--wrapper", "arm64", "--accel", "kvm"]) == 0
    assert capsys.readouterr().out == render_wrapper("arm64", "kvm")
    assert main(["--facts"]) == 0
    assert capsys.readouterr().out == facts_line() + "\n"
    assert main(["--unit"]) == 0
    assert capsys.readouterr().out == render_unit()


def test_main_refuses_an_unknown_arch_and_two_modes(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--image-pin", "riscv64"])
    assert e.value.code == 2
    assert "arm64" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["--unit", "--wrapper", "arm64"])
    with pytest.raises(SystemExit):
        main([])
    with pytest.raises(SystemExit) as e:
        main(["--wrapper", "amd64", "--accel", "xen"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["--unit", "--accel", "kvm"])  # the reboot guest's wrapper has its accelerator
    assert e.value.code == 2
    assert "--accel" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["--facts", "--arch", "amd64"])
    assert e.value.code == 2
    assert "--arch goes with --unit" in capsys.readouterr().err


def test_the_renderer_imports_under_bare_python3(tmp_path):
    """chaos.sh runs the renderer on test4's bare python3: stdlib only.

    Same technique as test_the_builder_imports_under_bare_python3: a subprocess whose
    ``sys.path`` holds only the repo root and the stdlib, run from ``tmp_path``.
    """
    code = (
        "import sys; sys.path = [p for p in sys.path if 'site-packages' not in p]; "
        f"sys.path.insert(0, {str(CHECKOUT_ROOT)!r}); "
        "from scripts.render_chaos_guest_seed import CHAOS_GUEST; "
        "print(CHAOS_GUEST.element)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ubu2404"


def test_tcg_is_the_default_accelerator_and_its_wrapper_is_what_it_always_was():
    assert ACCELS == ("tcg", "kvm")
    for arch in ARCHES:
        assert qemu_argv(arch) == qemu_argv(arch, "tcg")
        assert render_wrapper(arch) == render_wrapper(arch, "tcg")
        argv = qemu_argv(arch)
        assert argv[argv.index("-accel") + 1] == "tcg,thread=multi"


_LIVE = (
    "-smp 2 -m 1024 -display none -serial file:/home/vagrant/chaos-guest/console.log "
    "-monitor unix:/home/vagrant/chaos-guest/monitor.sock,server,nowait"
)
_DISKS = (
    "-drive if=virtio,format=qcow2,file=/home/vagrant/chaos-guest/ubu2404.qcow2 "
    "-drive if=virtio,format=raw,readonly=on,file=/home/vagrant/chaos-guest/seed.iso "
    "-nic user,model=virtio-net-pci,mac=52:54:00:c3:04:00 "
    "-nic tap,model=virtio-net-pci,script=no,downscript=no,ifname=ubeth-mgmt,mac=52:54:00:c3:04:01 "
    "-nic tap,model=virtio-net-pci,script=no,downscript=no,ifname=ubeth-data,mac=52:54:00:c3:04:02"
)
_TCG_COMMANDS = {
    "amd64": f"exec qemu-system-x86_64 -M q35 -cpu max -accel tcg,thread=multi {_LIVE} {_DISKS}",
    "arm64": (
        f"exec qemu-system-aarch64 -M virt -cpu cortex-a72 -accel tcg,thread=multi {_LIVE} "
        "-drive if=pflash,format=raw,readonly=on,file=/usr/share/AAVMF/AAVMF_CODE.fd "
        f"{_DISKS}"
    ),
}


@pytest.mark.parametrize("arch", ARCHES)
def test_the_tcg_command_is_the_one_the_live_guest_runs_as_text(arch):
    """The whole command, not a comparison with the renderer's own output: a changed machine, cpu
    or flag restarts the guest on the live VM, and fails here first."""
    assert render_wrapper(arch).splitlines()[-1] == _TCG_COMMANDS[arch]
    assert render_wrapper(arch, "tcg").splitlines()[-1] == _TCG_COMMANDS[arch]


def test_the_units_tap_lines_are_those_of_the_guest_scripts_library():
    """guest_tap_up and guest_tap_down (scripts/bed/guests/_lib.sh) make the TAPs of every other
    guest; the renderer is Python and cannot call them, so the two must say the same."""
    g = CHAOS_GUEST
    script = (
        f". {CHECKOUT_ROOT}/scripts/bed/provision/_lib.sh;"
        f". {CHECKOUT_ROOT}/scripts/bed/guests/_lib.sh;"
        + "".join(
            f"guest_tap_up {n.tap} {n.host_ip}; guest_tap_down {n.tap};" for n in guest_nics(g)
        )
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True, cwd=CHECKOUT_ROOT
    )
    lines = done.stdout.splitlines()
    unit = render_unit().splitlines()
    pre = [ln for ln in unit if ln.startswith("ExecStartPre=")]
    post = [ln for ln in unit if ln.startswith("ExecStopPost=")]
    assert pre == [lines[0], lines[2]]
    assert post == [lines[1], lines[3]]


@pytest.mark.parametrize("arch", ARCHES)
def test_kvm_changes_only_the_machine_cpu_and_accelerator(arch):
    tcg, kvm = qemu_argv(arch, "tcg"), qemu_argv(arch, "kvm")
    differing = {i for i, (a, b) in enumerate(zip(tcg, kvm, strict=True)) if a != b}
    assert len(tcg) == len(kvm)
    named = {tcg[i - 1] for i in differing}
    # x86: the same machine on both; arm64: virt takes the host's interrupt controller
    assert named == ({"-M", "-cpu", "-accel"} if arch == "arm64" else {"-cpu", "-accel"})
    assert kvm[kvm.index("-accel") + 1] == "kvm"
    assert kvm[kvm.index("-cpu") + 1] == "host"
    machine = kvm[kvm.index("-M") + 1]
    assert machine.endswith(",gic-version=host") == (arch == "arm64")


def test_the_facts_are_the_names_chaos_sh_reads_in_the_order_it_reads_them():
    fields = facts_line().split("\t")
    g = CHAOS_GUEST
    assert fields == [
        g.element,
        g.unit,
        g.home,
        g.wrapper,
        overlay_name(),
        ISO_NAME,
        str(g.disk_gb),
        "kept",
    ]
    assert facts_line(GUESTS["ubumod1"]).split("\t")[-1] == "fresh"
    assert qemu_argv("amd64").count(f"if=virtio,format=qcow2,file={g.home}/{overlay_name()}") == 1
    assert (
        qemu_argv("amd64").count(f"if=virtio,format=raw,readonly=on,file={g.home}/{ISO_NAME}") == 1
    )


def test_the_ubuntu_guests_scripts_read_their_facts_in_the_renderers_order():
    """The library both scripts source splits ``--facts`` into these names; a field added in the
    middle of one and not the other would shift every name after it."""
    guests = CHECKOUT_ROOT / "scripts" / "bed" / "guests"
    assert (
        "read -r ELEMENT UNIT HOME_DIR WRAPPER OVERLAY ISO DISK_GB DISK_KIND"
        in (guests / "_ubuntu.sh").read_text()
    )
    for script in ("chaos.sh", "ubuntu_modules.sh"):
        assert "read -r" not in (guests / script).read_text(), script


def test_the_vagrantfile_runs_the_script_and_holds_none_of_the_guest():
    """The provisioner is a call: its steps are chaos.sh's, tested in test_bed_guest_chaos."""
    vf = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    start = vf.index("def provision_chaos_guest(vm)")
    body = vf[start : vf.index("\n    end\n", start)]
    assert 'vm, "chaos", nil, "chaos-guest", dir: "guests"' in body
    assert "scripts/render_chaos_guest_seed.py" in body
    for word in ("qemu-img", "cloud-localds", "systemctl", "chaos-qemu-ubu2404", "render_chaos"):
        assert word not in body.replace("scripts/render_chaos_guest_seed.py", ""), word


def test_the_zephyr_define_calls_the_provisioner_last():
    vf = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    block = vf[vf.index(" do |zephyr|\n") :]
    block = block[: block.index("\n    end\n")]
    assert block.rstrip().splitlines()[-1].strip() == "provision_chaos_guest(zephyr)"


def test_the_hygiene_oracle_lists_the_guests_hold_file_as_staging_dirt():
    from tests._fixtures import bed_hygiene

    assert hold_of(CHAOS_GUEST).file in bed_hygiene._STAGING_PROBE


# --- the table of guests ------------------------------------------------------------------

GOLDEN = CHECKOUT_ROOT / "tests" / "unit" / "scripts" / "data" / "ubu2404_golden"
"""Every file the script rendered for the reboot guest before the module guests joined the
table, both architectures. A provisioned guest sees no change while these still match."""

MODULE_GUESTS = [g for g in GUESTS.values() if g is not CHAOS_GUEST]


def _golden(name: str) -> str:
    return (GOLDEN / name).read_text()


def test_the_reboot_guest_renders_what_it_always_rendered(tmp_path, capsys):
    assert GUESTS["ubu2404"] is CHAOS_GUEST
    assert main(["--dest", str(tmp_path)]) == 0
    for name in ("user-data", "meta-data", "network-config"):
        assert (tmp_path / name).read_text() == _golden(name), name
    assert render_user_data() == _golden("user-data")
    assert render_meta_data() == _golden("meta-data")
    assert render_network_config() == _golden("network-config")
    assert render_unit() == _golden("unit.service")
    assert facts_line() + "\n" == _golden("facts.txt")
    for arch in ARCHES:
        assert image_pin(arch).url in _golden(f"image-pin-{arch}.txt")
        assert main(["--image-pin", arch]) == 0
        assert capsys.readouterr().out == _golden(f"image-pin-{arch}.txt")
        for accel in ACCELS:
            assert render_wrapper(arch, accel) == _golden(f"wrapper-{arch}-{accel}.sh")
        assert render_wrapper(arch) == _golden(f"wrapper-{arch}-tcg.sh")


@pytest.mark.parametrize("extra", [[], ["--guest", "ubu2404"]])
def test_the_command_lines_chaos_sh_uses_print_the_goldens(capsys, extra):
    for arch in ARCHES:
        for accel in ACCELS:
            assert main(["--wrapper", arch, "--accel", accel, *extra]) == 0
            assert capsys.readouterr().out == _golden(f"wrapper-{arch}-{accel}.sh")
        assert main(["--wrapper", arch, *extra]) == 0
        assert capsys.readouterr().out == _golden(f"wrapper-{arch}-tcg.sh")
    assert main(["--unit", *extra]) == 0
    assert capsys.readouterr().out == _golden("unit.service")
    assert main(["--facts", *extra]) == 0
    assert capsys.readouterr().out == _golden("facts.txt")


def test_the_table_is_keyed_by_element_and_holds_two_module_guests():
    assert all(key == g.element for key, g in GUESTS.items())
    assert [g.element for g in MODULE_GUESTS] == ["ubumod1", "ubumod2"]
    assert [g.hop for g in MODULE_GUESTS] == ["test1", "test2"]
    assert [g.host_id for g in GUESTS.values()] == [f"{g.element}-qemu" for g in GUESTS.values()]


def test_the_module_guests_are_what_the_spec_says():
    one, two = MODULE_GUESTS
    assert (one.mgmt.subnet, one.mgmt.tap, one.mgmt.mac) == (
        "203.0.113.8/30",
        "ubmod1-mgmt",
        "52:54:00:c3:01:01",
    )
    assert (two.mgmt.subnet, two.mgmt.tap, two.mgmt.mac) == (
        "203.0.113.12/30",
        "ubmod2-mgmt",
        "52:54:00:c3:02:01",
    )
    for g in MODULE_GUESTS:
        assert (g.memory_mb, g.cpus, g.accel) == (512, 2, "kvm")
        assert (g.data, g.hold) == (None, None)
        assert g.users == CHAOS_GUEST.users
    assert (CHAOS_GUEST.accel, CHAOS_GUEST.kernel_release) == ("tcg", IMAGE_KERNEL_RELEASE)


def test_no_two_guests_share_an_identity():
    guests = list(GUESTS.values())
    columns = {
        "mac": [n.mac for g in guests for n in (g.nat, g.mgmt, *([g.data] if g.data else []))],
        "tap": [n.tap for g in guests for n in guest_nics(g)],
        "address": [a for g in guests for n in guest_nics(g) for a in (n.guest_ip, n.host_ip)],
        "subnet": [n.subnet for g in guests for n in guest_nics(g)],
        "unit": [g.unit for g in guests],
        "home": [g.home for g in guests],
        "wrapper": [g.wrapper for g in guests],
        "element": [g.element for g in guests],
        "host id": [g.host_id for g in guests],
        "hop": [g.hop for g in guests],
        "instance id": [g.instance_id for g in guests],
    }
    for what, values in columns.items():
        assert len(values) == len(set(values)), what


def test_tap_names_fit_the_kernels_limit_of_15_characters():
    for g in GUESTS.values():
        for nic in guest_nics(g):
            assert nic.tap is not None
            assert len(nic.tap) <= 15, nic.tap


def _host_key(directory):
    key = directory / "host-key"
    key.write_text("PRIVATE\n")
    (directory / "host-key.pub").write_text("PUBLIC\n")
    return key


@pytest.mark.parametrize("guest", MODULE_GUESTS, ids=lambda g: g.element)
def test_a_module_guest_renders_no_hold_and_no_reboot_override(guest, tmp_path):
    cfg = yaml.safe_load(render_user_data(guest))
    assert "write_files" not in cfg
    assert cfg["runcmd"] == ["chmod -x /etc/update-motd.d/*"], (
        "no hold: only the login message goes"
    )
    assert cfg["hostname"] == guest.element
    assert "shutdown_hold" not in render_user_data(guest)
    assert "JobTimeout" not in render_user_data(guest)
    with pytest.raises(ValueError, match=guest.element):
        hold_unit_text(guest)
    with pytest.raises(ValueError, match=guest.element):
        hold_script_text(guest)
    with pytest.raises(ValueError, match=guest.element):
        reboot_target_override_text(guest)
    key = _host_key(tmp_path)
    dest = tmp_path / "seed"
    assert main(["--dest", str(dest), "--guest", guest.element, "--host-key", str(key)]) == 0
    assert (dest / "user-data").read_text() == render_user_data(guest, key)
    assert (dest / "meta-data").read_text() == render_meta_data(guest)
    assert (dest / "network-config").read_text() == render_network_config(guest)


@pytest.mark.parametrize("guest", MODULE_GUESTS, ids=lambda g: g.element)
def test_a_module_guest_has_one_tap_and_its_own_files(guest, capsys):
    nets = yaml.safe_load(render_network_config(guest))["ethernets"]
    assert set(nets) == {"eth0", "eth1"}
    assert nets["eth1"]["addresses"] == [f"{guest.mgmt.guest_ip}/30"]
    argv = qemu_argv("amd64", None, guest)
    assert argv[argv.index("-accel") + 1] == "kvm"
    assert [a for a in argv if a.startswith("tap,")] == [
        f"tap,model=virtio-net-pci,script=no,downscript=no,ifname={guest.mgmt.tap},mac={guest.mgmt.mac}"
    ]
    assert f"file:{guest.home}/console.log" in argv
    assert f"if=virtio,format=qcow2,file={guest.home}/{overlay_name(guest)}" in argv
    assert main(["--facts", "--guest", guest.element]) == 0
    assert capsys.readouterr().out.split("\t")[0] == guest.element


# --- the guests the launcher runs ---------------------------------------------------------

LAUNCHER_OPTIONS_OWNED = ("-accel", "-serial", "-monitor", "-enable-kvm", "-no-reboot")


def test_a_module_guest_has_512_mb_and_the_reboot_guest_keeps_1024():
    assert {g.memory_mb for g in MODULE_GUESTS} == {512}
    assert CHAOS_GUEST.memory_mb == 1024


def test_only_the_module_guests_get_a_new_disk_at_each_start():
    assert {g.element: g.fresh_disk for g in GUESTS.values()} == {
        "ubu2404": False,
        "ubumod1": True,
        "ubumod2": True,
    }


@pytest.mark.parametrize("arch", ARCHES)
def test_the_unit_makes_the_disk_and_moves_the_console_before_the_guest_starts(arch):
    guest = GUESTS["ubumod1"]
    unit = render_unit(guest, arch, "tcg")
    lines = unit.splitlines()
    pre = next(i for i, ln in enumerate(lines) if ln.startswith("ExecStartPre="))
    assert pre < next(i for i, ln in enumerate(lines) if ln.startswith("ExecStart="))
    command = shlex.split(lines[pre].removeprefix("ExecStartPre="))
    assert command[:5] == ["/usr/bin/python3", "-B", guest.wrapper, "prepare", "--console-log"]
    options = dict(zip(command[4::2], command[5::2], strict=True))
    assert options == {
        "--console-log": console_log(guest),
        "--overlay": f"{guest.home}/ubumod1.qcow2",
        "--image": f"{guest.home}/{image_pin(arch).filename}",
        "--size-gb": str(guest.disk_gb),
    }
    assert "ExecStartPre" not in "\n".join(lines[pre + 1 :])


def test_a_fresh_disk_guest_needs_its_host_key(capsys, tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["--dest", str(tmp_path / "s"), "--guest", "ubumod1"])
    assert exc.value.code == 2
    assert "--host-key" in capsys.readouterr().err
    assert not (tmp_path / "s").exists()


def test_the_host_key_is_in_the_seed(tmp_path):
    key = _host_key(tmp_path)
    assert main(["--dest", str(tmp_path / "s"), "--guest", "ubumod1", "--host-key", str(key)]) == 0
    cfg = json.loads((tmp_path / "s/user-data").read_text().removeprefix("#cloud-config\n"))
    assert cfg["ssh_keys"] == {"ed25519_private": "PRIVATE\n", "ed25519_public": "PUBLIC\n"}


def test_the_reboot_guest_seed_has_no_key_unless_asked_and_a_key_needs_a_seed(tmp_path):
    assert "ssh_keys" not in render_user_data(CHAOS_GUEST)
    with pytest.raises(SystemExit) as exc:
        main(["--facts", "--host-key", str(_host_key(tmp_path))])
    assert exc.value.code == 2


def _launcher_command(unit: str) -> "list[str]":
    """The unit's ExecStart, split as systemd splits it (these arguments have no quotes)."""
    [line] = [x for x in unit.splitlines() if x.startswith("ExecStart=")]
    return shlex.split(line.removeprefix("ExecStart="))


def test_only_the_module_guests_are_run_by_the_launcher():
    assert [g.element for g in GUESTS.values() if g.launcher] == ["ubumod1", "ubumod2"]
    assert not CHAOS_GUEST.launcher


@pytest.mark.parametrize("arch", ARCHES)
def test_the_reboot_guests_command_is_the_machine_with_the_owned_options_put_back(arch):
    """One function chooses the machine; the reboot guest's command line and the launcher's
    machine arguments are the same arguments, cut where -accel, -serial and -monitor go."""
    machine = machine_args(arch, "tcg", CHAOS_GUEST)
    full = qemu_argv(arch, "tcg", CHAOS_GUEST)
    assert full[0] == qemu_binary(arch)
    owned = {"-accel", "-serial", "-monitor"}
    kept: "list[str]" = []
    skip = False
    for word in full[1:]:
        if skip:
            skip = False
        elif word in owned:
            skip = True
        else:
            kept.append(word)
    assert kept == machine
    for option in LAUNCHER_OPTIONS_OWNED:
        assert option not in machine


@pytest.mark.parametrize("guest", MODULE_GUESTS, ids=lambda g: g.element)
@pytest.mark.parametrize("arch", ARCHES)
def test_a_module_guests_unit_runs_the_launcher_with_the_machine_and_makes_no_tap(guest, arch):
    unit = render_unit(guest, arch)
    for lines in ("ExecStopPost=", "Restart="):
        assert lines not in unit, (
            "the launcher makes and removes the TAP, and the unit never restarts"
        )
    assert "\nUser=vagrant\n" in unit
    command = _launcher_command(unit)
    separator = command.index("--")
    launcher, machine = command[:separator], command[separator + 1 :]
    assert launcher[:4] == ["/usr/bin/python3", "-B", guest.wrapper, "run"]
    options = dict(zip(launcher[4::2], launcher[5::2], strict=True))
    assert options == {
        "--name": guest.element,
        "--tap": guest.mgmt.tap,
        "--tap-address": guest.mgmt.host_ip,
        "--tap-user": "vagrant",
        "--accel": "kvm",
        "--console-log": console_log(guest),
        "--monitor": f"{guest.home}/monitor.sock",
    }
    assert machine == [qemu_binary(arch), *machine_args(arch, None, guest)]
    for option in LAUNCHER_OPTIONS_OWNED:
        assert option not in machine, "the launcher refuses these from its caller"
    assert any(f"ifname={guest.mgmt.tap}," in word for word in machine), "the NIC names the TAP"


@pytest.mark.parametrize("guest", MODULE_GUESTS, ids=lambda g: g.element)
def test_a_module_guests_unit_has_nothing_systemd_would_read_as_its_own_syntax(guest):
    line = next(x for x in render_unit(guest, "amd64").splitlines() if x.startswith("ExecStart="))
    for special in "%$;\\\"'":
        assert special not in line, special


def test_the_accelerator_of_a_launcher_unit_is_the_one_asked_for_or_the_guests_own():
    guest = MODULE_GUESTS[0]
    own = _launcher_command(render_unit(guest, "amd64"))
    asked = _launcher_command(render_unit(guest, "amd64", "tcg"))
    assert own[own.index("--accel") + 1] == "kvm"
    assert asked[asked.index("--accel") + 1] == "tcg"
    assert "tcg,thread=multi" not in " ".join(asked), "the launcher adds the accelerator"
    assert " -accel " not in " ".join(asked)


def test_a_unit_takes_an_arch_exactly_when_the_launcher_runs_it():
    with pytest.raises(ValueError, match=r"ubumod1.*needs an arch"):
        render_unit(MODULE_GUESTS[0])
    with pytest.raises(ValueError, match=r"ubu2404.*wrapper"):
        render_unit(CHAOS_GUEST, "amd64")
    with pytest.raises(ValueError, match=r"ubu2404.*wrapper"):
        render_unit(CHAOS_GUEST, None, "kvm")
    with pytest.raises(ValueError, match=r"ubumod1.*no wrapper"):
        render_wrapper("amd64", None, MODULE_GUESTS[0])


def test_the_launcher_unit_is_one_the_renderers_cli_prints(capsys):
    for guest in MODULE_GUESTS:
        for arch in ARCHES:
            assert main(["--unit", "--guest", guest.element, "--arch", arch]) == 0
            assert capsys.readouterr().out == render_unit(guest, arch)
        assert main(["--unit", "--guest", guest.element, "--arch", "arm64", "--accel", "tcg"]) == 0
        assert capsys.readouterr().out == render_unit(guest, "arm64", "tcg")
    for argv in (
        ["--unit", "--guest", "ubumod1"],
        ["--wrapper", "amd64", "--guest", "ubumod1"],
        ["--unit", "--guest", "ubu2404", "--arch", "amd64"],
    ):
        with pytest.raises(SystemExit) as e:
            main(argv)
        assert e.value.code == 2, argv
        assert capsys.readouterr().err, argv


def test_a_guests_own_accelerator_is_printed_for_the_script_that_must_know_it(capsys):
    expected = {"ubu2404": "tcg", "ubumod1": "kvm", "ubumod2": "kvm"}
    for element, accel in expected.items():
        assert main(["--own-accel", "--guest", element]) == 0
        assert capsys.readouterr().out == accel + "\n"
    assert main(["--own-accel"]) == 0
    assert capsys.readouterr().out == "tcg\n", "the reboot guest, as for every mode"


def test_the_launchers_copy_is_the_program_the_unit_runs_and_is_in_the_guests_home():
    for guest in MODULE_GUESTS:
        assert guest.wrapper == f"{guest.home}/qemu_guest.py"


def test_a_guest_is_found_from_its_hop_and_an_unknown_hop_is_refused_by_name(capsys):
    assert [guest_on(g.hop) for g in GUESTS.values()] == list(GUESTS.values())
    assert main(["--guest-on", "test1"]) == 0
    assert capsys.readouterr().out == "ubumod1\n"
    with pytest.raises(SystemExit) as e:
        guest_on("test9")
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "test9" in err
    assert "test1" in err


def test_the_launched_guests_are_found_by_hop_and_the_reboot_guest_is_not_one_of_them(capsys):
    """The script that serves the module guests asks for launched guests only: on test4 it must
    find none, not the reboot guest that another script serves."""
    assert guest_on("test4") is CHAOS_GUEST
    assert [guest_on(g.hop, True) for g in MODULE_GUESTS] == MODULE_GUESTS
    with pytest.raises(SystemExit) as e:
        guest_on("test4", True)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "test4" in err
    assert "test1, test2" in err
    assert main(["--guest-on", "test2", "--launched"]) == 0
    assert capsys.readouterr().out == "ubumod2\n"
    with pytest.raises(SystemExit) as e:
        main(["--guest-on", "test4", "--launched"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["--facts", "--launched"])
    assert e.value.code == 2
    assert "--launched goes with --guest-on" in capsys.readouterr().err


def test_an_unknown_guest_is_refused_by_name_and_image_pins_take_no_guest(capsys):
    with pytest.raises(SystemExit) as e:
        guest_named("ubumod9")
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "ubumod9" in err
    assert "ubumod1" in err
    for argv in (
        ["--image-pin", "amd64", "--guest", "ubumod1"],
        ["--guest-on", "test1", "--guest", "ubu2404"],
    ):
        with pytest.raises(SystemExit) as e:
            main(argv)
        assert e.value.code == 2
        assert "--guest" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["--facts", "--guest", "ubumod9"])
    assert e.value.code == 2


# The image and the kernel it boots, taken together. The kernel is the linux-image version in
# the image's own manifest (release-<release>/ubuntu-24.04-server-cloudimg-<arch>.manifest,
# next to the image). Moving the pin without reading that manifest again leaves the kernel
# release of every guest wrong, so this pair is the one thing to change with a new pin.
PINNED_RELEASE_AND_KERNEL = ("20261017", "6.8.0-147-generic")


def test_the_kernel_release_belongs_to_the_pinned_image_release():
    assert {pin.release for pin in IMAGES} == {PINNED_RELEASE_AND_KERNEL[0]}, (
        "a new image pin: read the kernel release in the new image's manifest, set "
        "IMAGE_KERNEL_RELEASE and this pair together"
    )
    assert PINNED_RELEASE_AND_KERNEL[1] == IMAGE_KERNEL_RELEASE
    assert {g.kernel_release for g in GUESTS.values()} == {IMAGE_KERNEL_RELEASE}


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_the_headers_are_the_two_packages_of_the_images_kernel(arch):
    """A new image pin without new headers would leave these of the old kernel."""
    abi = IMAGE_KERNEL_RELEASE.removesuffix("-generic")
    common, generic = headers_pins(arch)
    assert re.fullmatch(rf"linux-headers-{abi}_{abi}\.\d+_all\.deb", common.filename)
    assert re.fullmatch(rf"linux-headers-{abi}-generic_{abi}\.\d+_{arch}\.deb", generic.filename)
    assert common.sha256 != generic.sha256
    for pin in (common, generic):
        assert re.fullmatch(r"[0-9a-f]{64}", pin.sha256)
        assert [url.rsplit("/", 1)[1] for url in pin.urls] == [pin.filename] * 2
        assert pin.urls[1].startswith("https://launchpad.net/"), "which keeps old packages"


def test_only_a_guest_with_a_new_disk_makes_no_login_message():
    """The reboot guest's seed stays as it was; a module guest's takes the execute bit from the
    scripts PAM runs at every login."""
    assert "update-motd" not in render_user_data(CHAOS_GUEST)
    assert "update-motd" not in _golden("user-data")
    for guest in MODULE_GUESTS:
        cfg = yaml.safe_load(render_user_data(guest))
        assert cfg["runcmd"] == ["chmod -x /etc/update-motd.d/*"]
