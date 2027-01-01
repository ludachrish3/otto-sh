"""Unit guards for the BusyBox guest image builder.

Everything here runs unprivileged on the dev VM against a FAKE busybox
binary and a FAKE kernel module — the builder's file-shaping logic is
architecture-independent. The real artifacts are only ever consumed on
test1 at provision time, and the per-guest bed smoke (Phase B) is the
live verification.
"""

import gzip
import hashlib
import re
import subprocess
from pathlib import Path

import pytest

from scripts.build_busybox_guest_images import (
    DROPBEAR_INITTAB_LINE,
    DROPBEAR_PIN,
    GUEST_TABLE,
    ROOT_SHADOW_HASH,
    bed_copies,
    build_initramfs_bytes,
    first_copy,
    main,
)
from tests._fixtures.paths import CHECKOUT_ROOT


def _parse_newc(blob: bytes) -> dict[str, dict]:
    """Minimal independent newc reader: name -> {mode, rdev, data}."""
    out = {}
    off = 0
    while True:
        assert blob[off : off + 6] == b"070701"
        hdr = blob[off + 6 : off + 110].decode("ascii")
        fields = [int(hdr[i : i + 8], 16) for i in range(0, 104, 8)]
        namesize, filesize = fields[11], fields[6]
        mode, rdevmaj, rdevmin = fields[1], fields[9], fields[10]
        name_off = off + 110
        name = blob[name_off : name_off + namesize - 1].decode("ascii")
        data_off = name_off + namesize
        data_off += (4 - (data_off % 4)) % 4
        data = blob[data_off : data_off + filesize]
        off = data_off + filesize
        off += (4 - (off % 4)) % 4
        if name == "TRAILER!!!":
            return out
        out[name] = {"mode": mode, "rdev": (rdevmaj, rdevmin), "data": data}


_ANCHOR = GUEST_TABLE[0]
"""The guest the per-image shaping tests are read off — bb1161, by identity.

Taken from the table rather than spelled out so the shaping assertions below
cannot drift from the bed's own first row; the table itself is pinned by
``test_the_guest_table_matches_the_pinned_bed_identities``.
"""


def _build(
    tmp_path: Path, guest, *, dropbear: bool = False, copied: bool = False
) -> dict[str, dict]:
    fake_busybox = tmp_path / f"busybox-{guest.version}"
    fake_busybox.write_bytes(b"\x7fELF-fake-busybox")
    fake_ko = tmp_path / "e1000.ko"
    fake_ko.write_bytes(b"fake-module")
    extra = {}
    if dropbear:
        binary = tmp_path / "dropbear"
        binary.write_bytes(b"\x7fELF-fake-dropbear")
        key = tmp_path / "dropbear_rsa_host_key"
        key.write_bytes(b"fake-dropbear-rsa-key")
        extra = {"dropbear": binary, "dropbear_host_key": key}
    blob = build_initramfs_bytes(
        fake_busybox, fake_ko, guest.element, guest.ip, copied=copied, **extra
    )
    return _parse_newc(gzip.decompress(blob))


@pytest.fixture
def image(tmp_path: Path) -> dict[str, dict]:
    return _build(tmp_path, _ANCHOR)


def test_the_archive_carries_console_and_null_device_nodes(image):
    console = image["dev/console"]
    assert console["mode"] & 0o170000 == 0o020000  # S_IFCHR
    assert console["rdev"] == (5, 1)
    null = image["dev/null"]
    assert null["mode"] & 0o170000 == 0o020000
    assert null["rdev"] == (1, 3)


def test_init_is_a_symlink_dispatching_the_init_applet(image):
    init = image["init"]
    assert init["mode"] & 0o170000 == 0o120000  # S_IFLNK
    assert init["data"] == b"bin/busybox"


def test_rcs_mounts_proc_before_running_install(image):
    rcs = image["etc/init.d/rcS"]["data"].decode()
    assert rcs.index("mount -t proc") < rcs.index("--install -s /bin")
    assert image["etc/init.d/rcS"]["mode"] & 0o111  # executable


def test_rcs_addresses_the_guests_own_slash_30_and_loads_the_nic_module(image):
    rcs = image["etc/init.d/rcS"]["data"].decode()
    assert "insmod /lib/modules/e1000.ko" in rcs
    assert f"ifconfig eth0 {_ANCHOR.ip} netmask 255.255.255.252 up" in rcs
    assert f"hostname {_ANCHOR.element}" in rcs
    assert image["lib/modules/e1000.ko"]["data"] == b"fake-module"
    # insmod BEFORE the eth0 config, not merely somewhere in the file: eth0
    # does not exist as an interface until the module is loaded, so the
    # reversed order configures nothing and the guest comes up unreachable —
    # with an rcS that still contains every line above.
    assert rcs.index("insmod /lib/modules/e1000.ko") < rcs.index("ifconfig eth0")


def test_rcs_configures_no_default_route(image):
    """No gateway, and that is the guests' egress story — assert it.

    The /30 peer is on-link, so a default route would have nothing to do; the
    reason to pin its ABSENCE is what the previous arrangement did. Under QEMU
    user-mode networking the guests took a default route to slirp's
    ``10.0.2.2``, which NATs through test1, which has internet — so every guest
    could reach the outside world. ``docs/architecture/subsystems/busybox-bed.md`` now tells
    operators they cannot. Re-adding a gateway line here would make that
    sentence false again silently: nothing else in the suite looks at egress,
    and a guest with a route still passes every reachability test there is.
    """
    rcs = image["etc/init.d/rcS"]["data"].decode()
    assert "route add default" not in rcs, (
        f"the guest rcS configures a default route — the bed's isolation claim "
        f"in docs/architecture/subsystems/busybox-bed.md is that it does not:\n{rcs}"
    )
    assert "10.0.2." not in rcs, (
        f"a QEMU user-mode (slirp) address survives in the guest rcS; these "
        f"guests are on real TAPs now:\n{rcs}"
    )


def test_every_guest_image_carries_its_own_address(tmp_path: Path):
    """Five images, five distinct addresses — the per-guest fact is per-guest.

    The bug this exists for shipped once already, in the arrangement this
    replaced: ``_rcs`` hardcoded ONE address (``10.0.2.15``) for all five,
    which was harmless only because slirp gave every guest its own private
    10.0.2.0/24 and the host never saw those addresses. On real TAPs the same
    shape is fatal and silent in the same way — the five images build, the five
    units start, and four guests answer ARP for an address that is not theirs.
    A single-guest assertion cannot see it: the anchor row above passes against
    a builder that ignores its ``ip`` argument entirely as long as bb1161's
    address is the constant. This one compares across the table.
    """
    seen = {}
    for guest in GUEST_TABLE:
        rcs = _build(tmp_path, guest, dropbear=True)["etc/init.d/rcS"]["data"].decode()
        assert f"ifconfig eth0 {guest.ip} netmask 255.255.255.252 up" in rcs, (
            f"{guest.element}'s rcS does not configure {guest.ip}:\n{rcs}"
        )
        assert f"hostname {guest.element}" in rcs
        seen[guest.element] = guest.ip
    assert len(set(seen.values())) == len(GUEST_TABLE), f"two bed guests share an address: {seen}"


def test_inittab_respawns_telnetd_with_an_explicit_login(image):
    inittab = image["etc/inittab"]["data"].decode()
    assert "::sysinit:/bin/busybox sh /etc/init.d/rcS" in inittab
    assert "::respawn:/bin/busybox telnetd -F -l /bin/login" in inittab


def test_a_console_port_puts_a_getty_on_ttys1_and_nothing_else_does():
    from scripts.build_busybox_guest_images import _inittab

    assert "ttyS1::respawn:/bin/busybox getty -L 115200 ttyS1 vt100\n" in _inittab("none", 2450)
    assert "ttyS1" not in _inittab("none", None)


def test_root_login_is_md5_crypt_and_shell_is_ash(image):
    assert image["etc/passwd"]["data"] == b"root:x:0:0:root:/root:/bin/sh\n"
    shadow = image["etc/shadow"]["data"].decode()
    assert shadow.startswith(f"root:{ROOT_SHADOW_HASH}:")
    # Full MD5-crypt shape: $1$bb$ + exactly 22 crypt-base64 chars. This
    # REDS on the builder's REPLACE_WITH placeholder — a prefix check
    # alone would let the placeholder ship.
    assert re.fullmatch(r"\$1\$bb\$[./0-9A-Za-z]{22}", ROOT_SHADOW_HASH)
    # /etc/securetty must NOT exist: BusyBox login treats a missing file
    # as "root allowed on any tty", which is what telnet login needs.
    assert "etc/securetty" not in image


def test_the_guest_table_matches_the_pinned_bed_identities():
    # `element` is pinned alongside the addresses because main() feeds it in as
    # the guest's hostname, and the lab data addresses the guests by exactly
    # these names — a typo here ships a bed whose hostnames and whose host
    # records disagree, which no address assertion can see.
    #
    # The /30 arithmetic (guest = 4n+1, tap = 4n+2) is spelled out literally
    # rather than computed: a generated expectation would agree with a
    # generator that had the same off-by-one as the table.
    assert [
        (g.version, g.element, g.ip, g.host_ip, g.tap, g.sshd, g.console_port) for g in GUEST_TABLE
    ] == [
        ("1.16.1", "bb1161", "198.51.100.1", "198.51.100.2", "bbeth-1161", "none", None),
        ("1.21.1", "bb1211", "198.51.100.5", "198.51.100.6", "bbeth-1211", "none", None),
        ("1.28.1", "bb1281", "198.51.100.9", "198.51.100.10", "bbeth-1281", "none", None),
        ("1.31.0", "bb1310", "198.51.100.13", "198.51.100.14", "bbeth-1310", "none", None),
        ("1.35.0", "bb1350", "198.51.100.17", "198.51.100.18", "bbeth-1350", "dropbear", 2450),
    ]


_DROPBEAR_GUEST = next((g for g in GUEST_TABLE if g.sshd == "dropbear"), None)
if _DROPBEAR_GUEST is None:
    raise AssertionError("GUEST_TABLE has no guest with sshd == 'dropbear'")


def test_exactly_one_guest_declares_an_sshd_and_it_is_the_newest():
    """One legacy-crypto cell, on the guest cheapest to make non-comparable:
    bb1350 is the chaos anchor and the newest pin. The other four keep the
    bed's ssh true-negative (spec 2026-09-23)."""
    assert [g.element for g in GUEST_TABLE if g.sshd == "dropbear"] == ["bb1350"]
    assert all(g.sshd in {"none", "dropbear"} for g in GUEST_TABLE)


def test_the_dropbear_pin_is_the_last_sha1_only_release():
    """2013.56 grew ECC and 2013.62 turns it on by default; asyncssh prefers it,
    so anything later tests the modern path with an old banner."""
    assert DROPBEAR_PIN.version == "2012.55"
    assert re.fullmatch(r"[0-9a-f]{64}", DROPBEAR_PIN.sha256)
    assert DROPBEAR_PIN.url == (
        "https://matt.ucc.asn.au/dropbear/releases/dropbear-2012.55.tar.bz2"
    )


def test_a_dropbear_guest_image_carries_the_daemon_its_key_and_a_respawn_line(tmp_path):
    image = _build(tmp_path, _DROPBEAR_GUEST, dropbear=True)
    assert image["bin/dropbear"]["mode"] == 0o100755
    assert image["bin/dropbear"]["data"] == b"\x7fELF-fake-dropbear"
    assert image["etc/dropbear"]["mode"] == 0o040755
    assert image["etc/dropbear/dropbear_rsa_host_key"]["mode"] == 0o100600
    assert image["etc/dropbear/dropbear_rsa_host_key"]["data"] == b"fake-dropbear-rsa-key"
    inittab = image["etc/inittab"]["data"].decode()
    assert DROPBEAR_INITTAB_LINE in inittab
    assert (
        DROPBEAR_INITTAB_LINE
        == "::respawn:/bin/dropbear -F -E -r /etc/dropbear/dropbear_rsa_host_key -p 22"
    )
    # telnetd stays: the guest's term is still telnet-first.
    assert "::respawn:/bin/busybox telnetd -F -l /bin/login" in inittab


def test_only_the_console_guest_image_carries_the_ttys1_getty(tmp_path):
    """The ``console_port`` column has an sshd-shaped twin: this is it.

    ``test_a_console_port_puts_a_getty_on_ttys1_and_nothing_else_does`` only
    calls ``_inittab`` directly — it cannot see the call site in
    ``cpio_newc_entries`` looking ``console_port`` up from ``GUEST_TABLE`` by
    hostname. A regression there (e.g. a stray ``_inittab(sshd, None)``)
    ships bb1350 with no getty on ttyS1 while every other test still passes,
    and the first place that shows up is a live `vagrant provision test1`.
    Table-driven, like ``test_the_other_images_are_byte_identical_...``
    above, so every guest is checked, not just the anchor.
    """
    for guest in GUEST_TABLE:
        inittab = _build(tmp_path, guest, dropbear=guest.sshd == "dropbear")["etc/inittab"][
            "data"
        ].decode()
        has_getty = "ttyS1::respawn:/bin/busybox getty -L 115200 ttyS1 vt100\n" in inittab
        assert has_getty == (guest.console_port is not None), guest.element


def test_a_guest_without_an_sshd_ships_no_dropbear_even_when_given_one(tmp_path):
    """The COLUMN decides, not the arguments: the provisioner passes the
    dropbear inputs unconditionally, and four guests must ignore them."""
    image = _build(tmp_path, _ANCHOR, dropbear=True)
    assert "bin/dropbear" not in image
    assert "etc/dropbear" not in image
    assert "dropbear" not in image["etc/inittab"]["data"].decode()


def test_an_unknown_hostname_is_refused_not_built_without_an_sshd(tmp_path):
    """A typo'd or stale hostname must not silently fall back to sshd="none":
    that fallback is how a guest could ship without its dropbear and nobody
    would notice until a live probe found the port closed."""
    with pytest.raises(ValueError, match="bb9999"):
        build_initramfs_bytes(tmp_path / "nope", tmp_path / "nope", "bb9999", "198.51.100.253")


def test_the_other_images_are_byte_identical_with_and_without_the_dropbear_inputs(tmp_path):
    for guest in GUEST_TABLE:
        if guest.sshd == "dropbear":
            continue
        kwargs = {}
        binary = tmp_path / "dropbear"
        binary.write_bytes(b"\x7fELF-fake-dropbear")
        key = tmp_path / "hostkey"
        key.write_bytes(b"k")
        busybox = tmp_path / f"busybox-{guest.version}"
        busybox.write_bytes(b"\x7fELF-fake-busybox")
        ko = tmp_path / "e1000.ko"
        ko.write_bytes(b"fake-module")
        plain = build_initramfs_bytes(busybox, ko, guest.element, guest.ip, **kwargs)
        given = build_initramfs_bytes(
            busybox, ko, guest.element, guest.ip, dropbear=binary, dropbear_host_key=key
        )
        assert plain == given, f"{guest.element}'s image changed when dropbear inputs were offered"


def test_main_refuses_the_dropbear_guest_without_its_inputs(tmp_path, monkeypatch, capsys):
    """Fail loud before building anything: a provisioner that forgot the two
    flags must not ship a bb1350 without its sshd while the stamps say fresh."""
    dest = tmp_path / "bed"
    kernel_module = tmp_path / "e1000.ko"
    kernel_module.write_bytes(b"fake-module")

    def fake_busybox_binary(release):
        artifact = tmp_path / f"busybox-{release.version}"
        artifact.write_bytes(b"\x7fELF-fake")
        return artifact

    monkeypatch.setattr("scripts.build_busybox_guest_images.busybox_binary", fake_busybox_binary)
    rc = main(["--dest", str(dest), "--kernel-module", str(kernel_module)])
    assert rc == 2
    assert "bb1350" in capsys.readouterr().err
    assert not list(dest.glob("initramfs-*")), "nothing may be built on a refused run"
    # --only a non-sshd guest is fine without the inputs.
    assert (
        main(["--dest", str(dest), "--kernel-module", str(kernel_module), "--only", "1.16.1"]) == 0
    )


def test_the_guest_slash_30s_do_not_collide_with_the_zephyr_beds():
    """TEST-NET-2 here, because TEST-NET-1 is already spoken for on a hop.

    The Zephyr instances take 192.0.2.x/30s on their own TAPs (see the
    ``zeth-*`` wrappers in the Vagrantfile). Both beds are QEMU-on-a-lab-VM
    with host-side addresses in the hop's routing table, so an overlapping
    block would be a routing accident that only shows up live. Documentation
    blocks are the cheap way to make the collision impossible, and picking a
    DIFFERENT one is the whole point — so pin the block, not just the offsets.
    """
    for guest in GUEST_TABLE:
        for address in (guest.ip, guest.host_ip):
            assert address.startswith("198.51.100."), (
                f"{guest.element} is addressed outside TEST-NET-2 at {address} — "
                "192.0.2.0/24 belongs to the Zephyr beds"
            )
        octet = int(guest.ip.rsplit(".", 1)[1])
        assert octet % 4 == 1, f"{guest.element}'s address {guest.ip} is not a /30 host"
        assert guest.host_ip == f"198.51.100.{octet + 1}", (
            f"{guest.element}'s tap address {guest.host_ip} is not the peer of {guest.ip}"
        )


# --- what the builder prints for the guest script -------------------------------
#
# busybox.sh reads the table and the dropbear pin from these two outputs and keeps
# no copy of either; what it writes from them is tested in test_bed_guest_busybox.py.


def _printed(flag: str, capsys) -> "list[list[str]]":
    assert main([flag]) == 0
    return [line.split("\t") for line in capsys.readouterr().out.splitlines()]


def test_table_prints_one_tab_separated_row_per_guest_in_table_order(capsys):
    """version, element, address, TAP-side address, TAP name, sshd, console port (``-`` for
    none) and key (the version): the shell splits on tabs, so no field may hold one or be empty."""
    rows = _printed("--table", capsys)
    assert rows == [
        [
            g.version,
            g.element,
            g.ip,
            g.host_ip,
            g.tap,
            g.sshd,
            "-" if g.console_port is None else str(g.console_port),
            g.version,
        ]
        for g in GUEST_TABLE
    ]
    assert all(field and " " not in field for row in rows for field in row)


def test_dropbear_pin_prints_version_checksum_and_url_on_one_line(capsys):
    assert _printed("--dropbear-pin", capsys) == [
        [DROPBEAR_PIN.version, DROPBEAR_PIN.sha256, DROPBEAR_PIN.url]
    ]


@pytest.mark.parametrize("flag", ["--table", "--dropbear-pin"])
def test_the_printing_flags_need_no_build_arguments_and_build_nothing(flag, tmp_path, capsys):
    """They run before the images exist, on a host that has built nothing."""
    before = sorted(tmp_path.iterdir())
    assert main([flag]) == 0
    assert capsys.readouterr().out.strip()
    assert sorted(tmp_path.iterdir()) == before


def test_a_build_still_refuses_to_start_without_its_destination_and_module(capsys):
    with pytest.raises(SystemExit) as refused:
        main([])
    assert refused.value.code == 2
    assert "--dest" in capsys.readouterr().err


def test_the_builder_imports_under_bare_python3(tmp_path):
    """The builder runs on test1's bare python3 — no uv env, no pytest.

    Differential: import the builder in a subprocess whose ``sys.path``
    holds ONLY the repo root and the stdlib — what
    ``python3 /vagrant/scripts/build_busybox_guest_images.py`` sees at
    provision time. Runs from ``tmp_path`` so the implicit cwd entry
    cannot stand in for the repo root. If the builder — or the fetch/pin
    layer it reaches through — ever grows a third-party import, this reds.

    Aimed at the BUILDER rather than at ``tests._fixtures.busybox``
    directly: the builder is what the guest's host runs, and its stdlib-only
    package shim, which keeps ``tests/__init__`` from running, is part of it.
    """
    import subprocess
    import sys

    repo_root = CHECKOUT_ROOT
    code = (
        "import sys; sys.path = [p for p in sys.path if 'site-packages' not in p]; "
        f"sys.path.insert(0, {str(repo_root)!r}); "
        "from scripts.build_busybox_guest_images import BUSYBOX_MATRIX; "
        "print(len(BUSYBOX_MATRIX))"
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
    assert proc.stdout.strip() == "5"


def test_main_rebuilds_and_announces_only_what_the_stamps_say_changed(
    tmp_path, monkeypatch, capsys
):
    """What the builder says it rebuilt is what it rewrote, and nothing else.

    The guest script restarts a guest from what is on disk, never from this output, but a
    builder that rewrote every image on every run would still change every guest's files,
    and one that skipped a stale image would leave the old one running behind a fresh stamp.
    Neither shape is visible to the per-image shaping tests above — they never call ``main``.

    Four runs against a fake artifact, one per branch of the skip predicate:
    cold, warm, stamp-corrupted, image-deleted.
    """
    dest = tmp_path / "bed"
    kernel_module = tmp_path / "e1000.ko"
    kernel_module.write_bytes(b"fake-module")
    dropbear = tmp_path / "dropbear"
    dropbear.write_bytes(b"\x7fELF-fake-dropbear")
    dropbear_host_key = tmp_path / "dropbear_rsa_host_key"
    dropbear_host_key.write_bytes(b"fake-dropbear-rsa-key")

    def fake_busybox_binary(release):
        # Version-distinct bytes: a builder that fed one artifact to every
        # guest would still satisfy a same-bytes fake.
        artifact = tmp_path / f"busybox-{release.version}"
        artifact.write_bytes(f"\x7fELF-fake-{release.version}".encode())
        return artifact

    monkeypatch.setattr("scripts.build_busybox_guest_images.busybox_binary", fake_busybox_binary)

    def run() -> "list[str]":
        """The versions this run rebuilt, from its own report."""
        argv = [
            "--dest",
            str(dest),
            "--kernel-module",
            str(kernel_module),
            "--dropbear",
            str(dropbear),
            "--dropbear-host-key",
            str(dropbear_host_key),
        ]
        assert main(argv) == 0
        report = capsys.readouterr().out.splitlines()
        return [line.split(":")[0] for line in report if ": rebuilt" in line]

    versions = [guest.version for guest in GUEST_TABLE]

    # Cold: every image built, every version reported.
    assert run() == versions
    built = {}
    for guest in GUEST_TABLE:
        image = dest / f"initramfs-{guest.version}.cpio.gz"
        stamp = dest / f"initramfs-{guest.version}.sha256"
        built[guest.version] = image.read_bytes()
        assert stamp.read_text().strip() == hashlib.sha256(image.read_bytes()).hexdigest()

    # Warm: nothing rebuilt, and no image is rewritten.
    mtimes = {
        g.version: (dest / f"initramfs-{g.version}.cpio.gz").stat().st_mtime_ns for g in GUEST_TABLE
    }
    assert run() == []
    assert mtimes == {
        g.version: (dest / f"initramfs-{g.version}.cpio.gz").stat().st_mtime_ns for g in GUEST_TABLE
    }

    # A stamp that disagrees with its image rebuilds THAT version alone —
    # this is what makes the skip a content decision rather than a
    # "the file is there" decision.
    (dest / "initramfs-1.28.1.sha256").write_text("dead" * 16 + "\n")
    assert run() == ["1.28.1"]
    assert (dest / "initramfs-1.28.1.sha256").read_text().strip() == hashlib.sha256(
        built["1.28.1"]
    ).hexdigest()

    # A matching stamp is not sufficient on its own: a missing image must
    # rebuild too, or a half-wiped $BED leaves the unit pointed at an
    # initramfs that no longer exists and only the next guest boot finds out.
    (dest / "initramfs-1.31.0.cpio.gz").unlink()
    assert run() == ["1.31.0"]
    assert (dest / "initramfs-1.31.0.cpio.gz").read_bytes() == built["1.31.0"]


# --- the stamp is withdrawn before the image is replaced -------------------------------------


def _fake_artifacts(tmp_path, monkeypatch, salt: "dict[str, str]"):
    def fake_busybox_binary(release):
        artifact = tmp_path / f"busybox-{release.version}"
        artifact.write_bytes(
            f"\x7fELF-fake-{release.version}-{salt.get(release.version, '')}".encode()
        )
        return artifact

    monkeypatch.setattr("scripts.build_busybox_guest_images.busybox_binary", fake_busybox_binary)


def test_a_cut_between_the_image_and_its_stamp_is_rebuilt_after_the_input_reverts(
    tmp_path, monkeypatch, capsys
):
    """Image B replaced, stamp A still there, then the input goes back to A: the stamp must not
    vouch for A over the image B that is on disk."""
    dest = tmp_path / "bed"
    module = tmp_path / "e1000.ko"
    module.write_bytes(b"module")
    argv = [
        "--dest", str(dest), "--kernel-module", str(module), "--only", "1.28.1",
    ]  # fmt: skip
    salt: "dict[str, str]" = {}
    _fake_artifacts(tmp_path, monkeypatch, salt)
    assert main(argv) == 0
    image = dest / "initramfs-1.28.1.cpio.gz"
    stamp = dest / "initramfs-1.28.1.sha256"
    image_a = image.read_bytes()

    salt["1.28.1"] = "b"
    real_write_text = Path.write_text

    def cut_before_the_stamp(self, *args, **kwargs):
        if self.name.endswith(".sha256"):
            raise KeyboardInterrupt("cut off")
        return real_write_text(self, *args, **kwargs)

    with monkeypatch.context() as cut:
        cut.setattr(Path, "write_text", cut_before_the_stamp)
        with pytest.raises(KeyboardInterrupt):
            main(argv)
    assert image.read_bytes() != image_a, "image B was published"

    salt.clear()
    capsys.readouterr()
    assert main(argv) == 0
    assert "1.28.1: rebuilt" in capsys.readouterr().out
    assert image.read_bytes() == image_a
    assert stamp.read_text().strip() == hashlib.sha256(image_a).hexdigest()


# --- every release the images need has a pin ------------------------------------------------


@pytest.mark.parametrize(
    "pins", [None, "{}", '{"busybox-1.28.1-x86_64": ""}'], ids=["no-file", "no-entry", "empty"]
)
def test_the_builder_refuses_a_release_without_a_pin_before_building_anything(
    tmp_path, monkeypatch, capsys, pins
):
    from tests._fixtures import busybox

    pins_file = tmp_path / "pins.json"
    if pins is not None:
        pins_file.write_text(pins)
    monkeypatch.setattr(busybox, "_PINS", pins_file)
    _fake_artifacts(tmp_path, monkeypatch, {})
    module = tmp_path / "e1000.ko"
    module.write_bytes(b"module")
    dest = tmp_path / "bed"
    assert main(["--check-pins"]) == 2
    assert "no pin" in capsys.readouterr().err
    assert main(["--dest", str(dest), "--kernel-module", str(module), "--only", "1.28.1"]) == 2
    assert not dest.exists(), "nothing is written for a release without a pin"


# --- the address on the kernel command line, and copies -------------------------------------


def _address_taken(image: "dict[str, dict]", tmp_path: Path, cmdline: str) -> str:
    """Run the rcS's own address lines under ``sh``, with *cmdline* as ``/proc/cmdline``."""
    rcs = image["etc/init.d/rcS"]["data"].decode()
    lines = rcs[rcs.index("\nip=") : rcs.index("/bin/busybox hostname")]
    (tmp_path / "cmdline").write_text(cmdline + "\n")
    program = 'bb() { case $1 in cat) cat "$CMDLINE" ;; *) echo "$@" ;; esac; }\n' + lines.replace(
        "/bin/busybox", "bb"
    )
    done = subprocess.run(
        ["sh", "-c", program],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin", "CMDLINE": str(tmp_path / "cmdline")},
    )
    return done.stdout.split()[2]


@pytest.mark.parametrize(
    ("cmdline", "address"),
    [
        ("console=ttyS0 rdinit=/init panic=-1", _ANCHOR.ip),
        ("console=ttyS0 rdinit=/init panic=-1 otto.guest_ip=198.51.100.113", "198.51.100.113"),
    ],
)
def test_a_copied_guest_takes_the_command_lines_address_else_the_baked_one(
    tmp_path, cmdline, address
):
    assert _address_taken(_build(tmp_path, _ANCHOR, copied=True), tmp_path, cmdline) == address


def test_a_guest_without_copies_has_the_image_it_always_had(image, tmp_path):
    """Another image would restart every guest of the local bed at its next provision."""
    told = _build(tmp_path, _ANCHOR, copied=True)["etc/init.d/rcS"]["data"].decode()
    own = image["etc/init.d/rcS"]["data"].decode()
    a, b = told.index("\nip="), told.index("/bin/busybox ifconfig eth0")
    assert own == (told[: a + 1] + told[b:]).replace("$ip", _ANCHOR.ip)


def test_the_table_has_a_row_per_copy_of_the_guest_asked_for(capsys):
    assert main(["--table", "--copies", "bb1350=3"]) == 0
    rows = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    mine = [row for row in rows if row[1] == "bb1350"]
    assert mine == [
        ["1.35.0", "bb1350", "198.51.100.17", "198.51.100.18", "bbeth-1350", "dropbear", "2450",
         "1.35.0"],
        ["1.35.0", "bb1350", "198.51.100.109", "198.51.100.110", "bbeth-1350-2", "dropbear",
         "2451", "1.35.0-2"],
        ["1.35.0", "bb1350", "198.51.100.113", "198.51.100.114", "bbeth-1350-3", "dropbear",
         "2452", "1.35.0-3"],
    ]  # fmt: skip
    assert [row[1] for row in rows if row[1] != "bb1350"] == [
        g.element for g in GUEST_TABLE if g.element != "bb1350"
    ]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("bb1350=2,bb1161=2", "only one guest"),
        ("bb1350=2,bb1161=1", "only one guest"),
        ("bb9999=2", "not a BusyBox guest"),
        ("bb1350=9", "bad copy count"),
    ],
)
def test_a_copy_request_the_bed_cannot_serve_is_refused(capsys, text, said):
    with pytest.raises(ValueError, match=said):
        bed_copies(text)
    assert main(["--table", "--copies", text]) == 2
    assert said in capsys.readouterr().err


def test_no_copies_asked_is_no_guest_copied():
    assert bed_copies("") == {}
    assert first_copy("bb1350").key == "1.35.0"
