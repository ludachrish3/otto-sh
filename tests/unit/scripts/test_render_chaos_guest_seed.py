"""Unit guards for the chaos guest seed/wrapper/unit renderer."""

import shlex
import subprocess
import sys

import pytest
import yaml

from scripts.render_chaos_guest_seed import (
    ACCELS,
    ARCHES,
    CHAOS_GUEST,
    ISO_NAME,
    facts_line,
    hold_script_text,
    hold_unit_text,
    image_pin,
    main,
    overlay_name,
    qemu_argv,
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
    assert (g.data.netdev, g.data.tap, g.data.guest_ip, g.data.host_ip, g.data.subnet) == (
        "eth2",
        "ubeth-data",
        "203.0.113.5",
        "203.0.113.6",
        "203.0.113.4/30",
    )
    assert g.nat.netdev == "eth0"
    assert g.nat.tap is None
    assert g.nat.guest_ip is None
    macs = (g.nat.mac, g.mgmt.mac, g.data.mac)
    assert len(set(macs)) == 3
    assert all(m.startswith("52:54:00:") for m in macs)
    assert [(u.login, u.password, u.sudo) for u in g.users] == [
        ("vagrant", "vagrant", True),
        ("test", "Password1", False),
    ]
    assert (g.memory_mb, g.cpus, g.disk_gb, g.hold_timeout_stop_s, g.reboot_job_timeout_s) == (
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
    for nic in (CHAOS_GUEST.mgmt, CHAOS_GUEST.data):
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
        "match": {"macaddress": g.data.mac},
        "set-name": "eth2",
        "addresses": ["203.0.113.5/30"],
    }


def test_meta_data_pins_the_instance_id_so_cloud_init_runs_once():
    expected = f"instance-id: {CHAOS_GUEST.instance_id}\nlocal-hostname: ubu2404\n"
    assert render_meta_data() == expected


def test_image_pins_cover_both_arches_from_one_dated_release():
    pins = {p.arch: p for p in CHAOS_GUEST.images}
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
    assert f"ifname={g.data.tap},mac={g.data.mac}" in nics[2]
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
    for nic in (g.mgmt, g.data):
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
        main(["--unit", "--accel", "kvm"])
    assert e.value.code == 2
    assert "--wrapper" in capsys.readouterr().err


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
            f"guest_tap_up {n.tap} {n.host_ip}; guest_tap_down {n.tap};" for n in (g.mgmt, g.data)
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
    ]
    assert qemu_argv("amd64").count(f"if=virtio,format=qcow2,file={g.home}/{overlay_name()}") == 1
    assert (
        qemu_argv("amd64").count(f"if=virtio,format=raw,readonly=on,file={g.home}/{ISO_NAME}") == 1
    )


def test_chaos_sh_reads_its_facts_in_the_renderers_order():
    """The script splits ``--facts`` into these names; a field added in the middle of one and not
    the other would shift every name after it."""
    text = (CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "chaos.sh").read_text()
    assert "read -r ELEMENT UNIT HOME_DIR WRAPPER OVERLAY ISO DISK_GB" in text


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

    assert CHAOS_GUEST.hold_file in bed_hygiene._STAGING_PROBE
