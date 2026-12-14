"""Unit guards for the kmodcov guest image builder.

Everything here runs unprivileged on the dev VM: the recipe and its
configuration fragments are read as committed, and the initramfs is built
from FAKE busybox and dropbear binaries (its shaping does not depend on
what the binaries are). The kernel builds and the QEMU smoke boot are the
builder's own `build` and `smoke` subcommands, run by hand.
"""

import gzip
import hashlib
import re
import time
from pathlib import Path

import pytest

from scripts.build_kmodcov_guest_images import (
    _SHIMS,
    GUEST_IDS,
    MACHINE_OPTIONS,
    RECIPE_DIR,
    SYSLOG_FILE,
    SYSLOG_ROTATE_KB,
    BuildError,
    OttoTelnet,
    PinMismatchError,
    apply_frag,
    build_env,
    build_initramfs_bytes,
    console_findings,
    deterministic_tar_xz,
    fetch,
    frag_lines,
    image_pin_mismatch,
    kernel_frags,
    load_recipe,
    logins_run_verdict,
    logins_verdict,
    missing_symbols,
    normalise_config_stamp,
    provision_recipe,
    required_lost,
    required_symbols,
    smoke_verdict,
    telnet_login_ready,
    verify_sha256,
)


def _parse_newc(blob: bytes) -> dict[str, dict]:
    """Minimal independent newc reader: name -> {mode, mtime, data}."""
    out = {}
    off = 0
    while True:
        assert blob[off : off + 6] == b"070701"
        hdr = blob[off + 6 : off + 110].decode("ascii")
        fields = [int(hdr[i : i + 8], 16) for i in range(0, 104, 8)]
        namesize, filesize = fields[11], fields[6]
        name_off = off + 110
        name = blob[name_off : name_off + namesize - 1].decode("ascii")
        data_off = name_off + namesize
        data_off += (4 - (data_off % 4)) % 4
        data = blob[data_off : data_off + filesize]
        off = data_off + filesize
        off += (4 - (off % 4)) % 4
        if name == "TRAILER!!!":
            return out
        out[name] = {"mode": fields[1], "mtime": fields[5], "data": data}


def _fakes(tmp_path: Path) -> "tuple[Path, Path, Path]":
    paths = []
    for name in ("busybox", "dropbear", "dropbearkey"):
        p = tmp_path / name
        p.write_bytes(b"\x7fELF fake " + name.encode())
        paths.append(p)
    return paths[0], paths[1], paths[2]


def _initramfs(tmp_path: Path) -> bytes:
    busybox, dropbear, dropbearkey = _fakes(tmp_path)
    return build_initramfs_bytes(busybox, dropbear, dropbearkey)


def _members(tmp_path: Path) -> dict[str, dict]:
    return _parse_newc(gzip.decompress(_initramfs(tmp_path)))


def test_the_guest_ids_are_the_five_of_the_first_landing():
    assert GUEST_IDS == ["kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64"]
    assert sorted(load_recipe()["kernels"]) == sorted(GUEST_IDS)


def test_recipe_pins_every_source():
    recipe = load_recipe()
    for gid, kernel in recipe["kernels"].items():
        assert re.fullmatch(r"[0-9a-f]{64}", kernel["source"]["sha256"]), gid
        assert kernel["source"]["url"].startswith("https://"), gid
        assert kernel["arch"] in ("x86_64", "i386"), gid
        assert kernel["cc"] == ("gcc-4.7 -m32" if kernel["arch"] == "i386" else "gcc-4.7"), gid
        for patch in kernel["patches"]:
            assert (RECIPE_DIR / "patches" / patch).is_file(), (gid, patch)
        for frag in kernel["frags"]:
            assert (RECIPE_DIR / "config" / frag).is_file(), (gid, frag)
    for name, files in recipe["userland_sources"].items():
        for f in files:
            assert re.fullmatch(r"[0-9a-f]{64}", f["sha256"]), name
    for word in ("64", "32"):
        apks = recipe["dropbear_apks"][word]
        for package in ("build-base", "gcc", "musl-dev", "make"):
            assert any(f"-{package}-" in a["name"] for a in apks), (word, package)
        for apk in apks:
            assert re.fullmatch(r"[0-9a-f]{64}", apk["sha256"]), apk["name"]
            assert apk["name"].startswith("alpine-v3.5-"), apk["name"]
    names = [a["name"] for w in ("64", "32") for a in recipe["dropbear_apks"][w]]
    assert len(names) == len(set(names)), "mirror names must not collide across word sizes"


_LOADER = re.compile(r"(?:arch/[^/]+/)?kernel/module(?:[^/]*|/[^/]+)\.c")
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def patched_files(text: str) -> list[str]:
    """Each file a unified diff changes, by its path below the tree's top.

    Hunk bodies are skipped by their line counts, so a removed line that
    begins with "-- " is never read as a file header.
    """
    files = []
    old = new = 0
    for line in text.splitlines():
        if old > 0 or new > 0:
            if line.startswith("-"):
                old -= 1
            elif line.startswith("+"):
                new -= 1
            elif not line.startswith("\\"):
                old -= 1
                new -= 1
            continue
        hunk = _HUNK.match(line)
        if hunk:
            old = int(hunk.group(1) or 1)
            new = int(hunk.group(2) or 1)
        elif line.startswith(("--- ", "+++ ")) and line.split()[1] != "/dev/null":
            files.append(line.split()[1].split("/", 1)[1])
    return files


def test_a_removed_line_beginning_with_two_dashes_is_not_a_header():
    diff = (
        "--- a/kernel/mutex.c\t2026\n"
        "+++ b/kernel/mutex.c\t2026\n"
        "@@ -1,2 +1,1 @@\n"
        "--- a/kernel/module.c is only text\n"
        " keep\n"
    )
    assert patched_files(diff) == ["kernel/mutex.c", "kernel/mutex.c"]


def test_no_guest_kernel_patch_touches_the_module_loader():
    """The guests are the kernels users run: a module otto builds must load on them as shipped."""
    for gid, kernel in load_recipe()["kernels"].items():
        for patch in kernel["patches"]:
            for path in patched_files((RECIPE_DIR / "patches" / patch).read_text()):
                assert not _LOADER.fullmatch(path), (gid, patch, path)


@pytest.mark.parametrize(
    ("path", "loader"),
    [
        ("kernel/module.c", True),
        ("arch/x86_64/kernel/module.c", True),
        ("arch/x86/kernel/module_64.c", True),
        ("arch/i386/kernel/module.c", True),
        ("kernel/mutex.c", False),
        ("kernel/module/main.c", True),
        ("kernel/module/kallsyms.c", True),
        ("arch/i386/kernel/Makefile", False),
    ],
)
def test_the_loader_pattern_names_every_module_loader_file(path, loader):
    assert bool(_LOADER.fullmatch(path)) is loader
    assert patched_files(f"--- a/{path}\t2026\n+++ b/{path}\t2026\n") == [path, path]


_DEBUG_ALWAYS = [
    "CONFIG_DEBUG_KERNEL",
    "CONFIG_DEBUG_MUTEXES",
    "CONFIG_DEBUG_SPINLOCK",
    "CONFIG_DEBUG_SLAB",
    "CONFIG_DEBUG_SPINLOCK_SLEEP",
    "CONFIG_SMP",
    "CONFIG_PREEMPT",
    "CONFIG_DEBUG_FS",
    "CONFIG_E1000",
    "CONFIG_MODULE_UNLOAD",
    "CONFIG_PCI",
]


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_every_kernel_has_debug_frag(gid):
    kernel = load_recipe()["kernels"][gid]
    merged = dict(frag_lines(kernel_frags(kernel)))
    for symbol in _DEBUG_ALWAYS:
        assert merged.get(symbol) == "y", (gid, symbol)
    minor = int(kernel["version"].split(".")[2])
    assert (merged.get("CONFIG_PROVE_LOCKING") == "y") == (minor >= 18), gid
    assert (merged.get("CONFIG_DEBUG_KMEMLEAK") == "y") == (minor >= 31), gid
    assert merged.get("CONFIG_DEBUG_VM") == "y", gid
    for symbol, since in _ARRIVED.items():
        assert (merged.get(f"CONFIG_{symbol}") == "y") == (minor >= since), (gid, symbol)
    assert (merged.get("CONFIG_DEBUG_HIGHMEM") == "y") == (kernel["arch"] == "i386"), gid
    # On where it was measured to boot: 2.6.25 both word sizes (see check_notes).
    pagealloc = kernel["version"].startswith("2.6.25")
    assert (merged.get("CONFIG_DEBUG_PAGEALLOC") == "y") == pagealloc, gid
    assert "CONFIG_GCOV_KERNEL" not in merged, gid
    assert "CONFIG_DEBUG_KOBJECT" not in merged, gid
    assert "DEBUG_KOBJECT" in kernel["check_notes"], gid


_ARRIVED = {
    "DEBUG_LIST": 22,
    "DEBUG_SG": 24,
    "DEBUG_RT_MUTEXES": 18,
    "DEBUG_NOTIFIERS": 29,
    "DEBUG_WRITECOUNT": 27,
    "DEBUG_OBJECTS": 26,
    "DEBUG_OBJECTS_FREE": 26,
    "DETECT_HUNG_TASK": 30,
}
"""First minor version that has each check; the guests sit at 16, 25 and 32, so
only on/off per guest is asserted, not the exact boundary."""


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_the_required_set_covers_every_check_the_fragments_turn_on(gid):
    kernel = load_recipe()["kernels"][gid]
    turned_on = {
        s.removeprefix("CONFIG_")
        for s, v in frag_lines(
            [f for f in kernel_frags(kernel) if not f.name.startswith(("base", "net"))]
        )
        if v == "y"
    }
    assert turned_on <= {c.removeprefix("CONFIG_") for c in required_symbols(kernel)}, gid


def test_required_lost_names_a_check_oldconfig_dropped():
    frag = [("CONFIG_DEBUG_LIST", "y"), ("CONFIG_NETDEV_1000", "y"), ("CONFIG_SMP", "y")]
    config = "CONFIG_SMP=y\n# CONFIG_DEBUG_LIST is not set\n"
    assert required_lost(config, frag, {"CONFIG_DEBUG_LIST", "CONFIG_SMP"}) == ["CONFIG_DEBUG_LIST"]
    assert required_lost(config, frag, {"CONFIG_SMP"}) == []


def test_apply_frag_strips_every_earlier_spelling_then_appends():
    config = "CONFIG_A=y\n# CONFIG_B is not set\nCONFIG_C=y\nCONFIG_PREEMPT_NONE=y\n"
    frag = [("CONFIG_B", "y"), ("CONFIG_PREEMPT_NONE", None), ("CONFIG_A", "y")]
    out = apply_frag(config, frag)
    assert out == "CONFIG_C=y\nCONFIG_B=y\n# CONFIG_PREEMPT_NONE is not set\nCONFIG_A=y\n"


def test_missing_symbols_names_what_oldconfig_dropped():
    config = "CONFIG_A=y\n# CONFIG_B is not set\n"
    assert missing_symbols(config, [("CONFIG_A", "y"), ("CONFIG_B", "y"), ("CONFIG_C", None)]) == [
        "CONFIG_B"
    ]


def test_build_env_fixes_timestamps_user_and_host():
    env = build_env(load_recipe())
    assert env["KBUILD_BUILD_USER"] == "otto"
    assert env["KBUILD_BUILD_HOST"] == "otto"
    assert re.fullmatch(r"\d+", env["SOURCE_DATE_EPOCH"])
    assert env["KBUILD_BUILD_TIMESTAMP"]
    # Trees before 2.6.37 read neither variable: the build runs with shims for
    # the commands their mkcompile_h asks instead, fed from the same values.
    assert env["PATH"].split(":")[0] == "/otto-shims"
    assert env["TZ"] == "UTC"
    assert env["LC_ALL"] == "C"


def test_the_shims_answer_mkcompile_h_and_gzip_from_the_recipe():
    assert set(_SHIMS) >= {"date", "whoami", "hostname", "dnsdomainname", "domainname", "gzip"}
    assert "-n" in _SHIMS["gzip"], "gzip from stdin stamps its header with the build time"


def test_normalise_config_stamp_replaces_kconfigs_write_time():
    config = "#\n# Automatically generated make config: don't edit\n# Sat Dec 12 00:58:44 2026\n#\n"
    header = (
        "/*\n * Automatically generated C config: don't edit\n * Sat Dec 12 00:58:44 2026\n */\n"
    )
    stamp = "Fri Dec 11 00:00:00 UTC 2026"
    assert normalise_config_stamp(config, stamp).splitlines()[2] == f"# {stamp}"
    assert normalise_config_stamp(header, stamp).splitlines()[2] == f" * {stamp}"
    body = "CONFIG_A=y\n#define PCI_DEVICE_ID_PROMISE_20265 0x0d30\n"
    assert normalise_config_stamp(body, stamp) == body


def test_initramfs_is_deterministic(tmp_path):
    first = _initramfs(tmp_path)
    second = _initramfs(tmp_path)
    assert first == second
    assert gzip.decompress(first)  # a gzip whose header mtime is 0
    assert first[4:8] == b"\0\0\0\0"
    assert all(m["mtime"] == 0 for m in _members(tmp_path).values())


def test_initramfs_members_are_sorted(tmp_path):
    names = list(_members(tmp_path))
    assert names == sorted(names)


def test_initramfs_has_telnetd_and_dropbear(tmp_path):
    members = _members(tmp_path)
    for name in (
        "bin/busybox",
        "bin/dropbear",
        "bin/dropbearkey",
        "init",
        "dev/console",
        "dev/ttyS0",
    ):
        assert name in members, name
    assert members["lib/modules"]["mode"] == 0o040755
    inittab = members["etc/inittab"]["data"].decode()
    assert "telnetd -F -l /bin/login" in inittab
    assert "/etc/init.d/sshd" in inittab
    assert "ttyS0::respawn:" in inittab
    sshd = members["etc/init.d/sshd"]["data"].decode()
    assert "dropbearkey -t rsa" in sshd
    assert "-F -r" in sshd
    assert "-E" not in sshd


def test_initramfs_rcs_brings_eth0_up_with_its_lab_address(tmp_path):
    rcs = _members(tmp_path)["etc/init.d/rcS"]["data"].decode()
    assert "/proc/cmdline" in rcs
    assert "otto.ip=" in rcs
    assert re.search(r"ifconfig eth0 \"?\$ip\"? netmask \"?\$mask\"? up", rcs)
    assert "insmod" not in rcs, "e1000 is built in; the image carries no driver module"


def test_deterministic_tar_xz_is_byte_stable_and_sorted(tmp_path):
    root = tmp_path / "tree"
    (root / "b").mkdir(parents=True)
    (root / "b" / "x").write_text("x")
    (root / "a").write_text("a")
    (root / "link").symlink_to("a")
    one = deterministic_tar_xz(root, tmp_path / "one.tar.xz", "tree")
    (root / "a").touch()
    two = deterministic_tar_xz(root, tmp_path / "two.tar.xz", "tree")
    assert one.read_bytes() == two.read_bytes()
    import tarfile

    with tarfile.open(one) as tar:
        members = tar.getmembers()
    assert [m.name for m in members] == ["tree", "tree/a", "tree/b", "tree/b/x", "tree/link"]
    assert {(m.mtime, m.uid, m.gid, m.uname, m.gname) for m in members} == {(0, 0, 0, "", "")}


def test_fetch_refuses_a_download_that_does_not_match_its_pin(tmp_path, monkeypatch):
    import io
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"tampered"))
    entry = {"url": "https://example.invalid/linux-2.6.16.62.tar.gz", "sha256": "0" * 64}
    cache = tmp_path / "cache"
    with pytest.raises(PinMismatchError):
        fetch(entry, cache, [])
    assert list(cache.iterdir()) == [], "neither the partial file nor a target is left"


def test_fetch_takes_a_matching_local_copy_without_downloading(tmp_path, monkeypatch):
    import urllib.request

    def refuse(*_a, **_k):
        raise AssertionError("downloaded although a verified local copy exists")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    (mirror / "src.tar.gz").write_bytes(b"pinned")
    entry = {
        "url": "https://example.invalid/src.tar.gz",
        "sha256": hashlib.sha256(b"pinned").hexdigest(),
    }
    assert fetch(entry, tmp_path / "cache", [mirror]) == mirror / "src.tar.gz"


def test_console_findings_catch_a_hung_task_and_a_warn():
    console = (
        "INFO: task kworker:12 blocked for more than 120 seconds.\n"
        "WARNING: at kernel/foo.c:1 bar()\nOTTO_GUEST_UP\n"
    )
    assert console_findings(console) == [
        "INFO: task kworker:12 blocked for more than",
        "WARNING: at",
    ]
    assert console_findings("kg2616-64 login: \n") == []


def test_verify_sha256_refuses_a_file_that_does_not_match(tmp_path):
    f = tmp_path / "linux.tar.gz"
    f.write_bytes(b"not the pinned bytes")
    with pytest.raises(PinMismatchError, match="re-pin"):
        verify_sha256(f, "0" * 64)
    verify_sha256(f, hashlib.sha256(b"not the pinned bytes").hexdigest())


def test_a_smoke_that_raises_mid_run_still_names_its_step_and_time():
    result = {
        "telnet_ready_s": 3.0,
        "step": "telnet Password: prompt",
        "step_started_s": 3.5,
        "error": "TimeoutError: no 'Password: ' within 30 s",
        "failed_after_s": 33.6,
    }
    ok, reason = smoke_verdict(result)
    assert not ok
    assert "telnet Password: prompt" in reason
    assert "33.6" in reason
    assert "TimeoutError" in reason


_PASS = {
    "telnet_ready_s": 2.0,
    "release": "2.6.16.62",
    "insmod_rc": "0",
    "rmmod_rc": "0",
    "ssh": "2.6.16.62",
    "syslog": "ok",
    "console_findings": [],
    "guest_up": True,
    "step": "done",
}


def test_smoke_verdict_passes_without_any_serial_login_prompt():
    assert smoke_verdict(_PASS) == (True, "pass")


def test_smoke_verdict_fails_when_the_kernel_log_was_not_captured():
    ok, reason = smoke_verdict({**_PASS, "guest_up": False})
    assert not ok
    assert "OTTO_GUEST_UP" in reason


def test_smoke_verdict_fails_when_telnet_never_read_a_release():
    ok, reason = smoke_verdict({**_PASS, "release": "", "ssh": ""})
    assert not ok
    assert "ssh uname -r" in reason


def test_smoke_verdict_fails_when_telnet_never_offers_login():
    ok, reason = smoke_verdict({**_PASS, "telnet_ready_s": None})
    assert not ok
    assert reason.startswith("telnet offered no login: within")


def test_smoke_verdict_fails_when_ssh_fails():
    ok, reason = smoke_verdict({**_PASS, "ssh": "FAILED: ConnectionLost: closed"})
    assert not ok
    assert "ssh" in reason
    assert "ConnectionLost" in reason
    assert not smoke_verdict({**_PASS, "ssh": "2.6.25.20"})[0]


def test_smoke_verdict_fails_on_a_kernel_complaint_in_the_serial_log():
    ok, reason = smoke_verdict({**_PASS, "console_findings": ["Oops"]})
    assert not ok
    assert "Oops" in reason
    assert "insmod rc 1" in smoke_verdict({**_PASS, "insmod_rc": "1"})[1]
    assert "poweroff" in smoke_verdict({**_PASS, "step": "poweroff"})[1]


def test_console_findings_catch_recursive_locking_and_unknown_relocations():
    console = (
        "[ INFO: possible recursive locking detected ]\n"
        "otto_smoke: Unknown relocation: 4\nfoo: Unknown rela relocation: 42\n"
    )
    assert "INFO: possible" in console_findings(console)
    # Each loader's spelling on its own: i386 says "relocation", x86_64 "rela relocation".
    assert console_findings("otto_smoke: Unknown relocation: 4\n") == ["Unknown relocation"]
    assert console_findings("foo: Unknown rela relocation: 42\n") == ["Unknown rela"]


def test_console_findings_catch_rcs_reporting_syslogd_never_bound():
    found = console_findings("OTTO_GUEST syslogd did not bind /dev/log\n")
    assert found == ["syslogd did not bind"]


def _fake_telnetd(delay: float, banner: bytes):
    """Listen on a free port; after *delay* s accept connections and send *banner*."""
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    stop = threading.Event()

    def serve():
        time.sleep(delay)
        srv.listen(4)
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            with conn:
                conn.sendall(banner)
                stop.wait(0.5)

    threading.Thread(target=serve, daemon=True).start()
    return port, stop, srv


def test_telnet_login_ready_waits_for_the_port_to_offer_login():
    port, stop, srv = _fake_telnetd(1.0, b"\xff\xfd\x18\r\nkg2616-64 login: ")
    try:
        tn = telnet_login_ready(port, 15)
        assert tn is not None
        tn.close()
    finally:
        stop.set()
        srv.close()


def test_telnet_login_ready_gives_up_at_its_deadline():
    port, stop, srv = _fake_telnetd(0.0, b"no prompt here\r\n")
    started = time.monotonic()
    try:
        assert telnet_login_ready(port, 2) is None
    finally:
        stop.set()
        srv.close()
    assert time.monotonic() - started < 10


def test_required_lost_checks_a_required_symbol_no_fragment_sets():
    frag = [("CONFIG_SMP", "y")]
    config = "CONFIG_SMP=y\n# CONFIG_ACPI is not set\n"
    assert required_lost(config, frag, {"CONFIG_SMP", "CONFIG_ACPI"}) == ["CONFIG_ACPI"]
    assert required_lost(config + "CONFIG_ACPI=y\n", frag, {"CONFIG_SMP", "CONFIG_ACPI"}) == []


def test_the_build_image_is_refused_unless_its_label_is_the_provision_recipe():
    pinned = "11a91afc" * 8
    assert image_pin_mismatch("otto-kmodcov-kernel:2.6.32", pinned, pinned) is None
    other = image_pin_mismatch("otto-kmodcov-kernel:2.6.32", "0" * 64, pinned)
    assert other is not None
    assert "0" * 64 in other
    assert pinned in other
    absent = image_pin_mismatch("otto-kmodcov-kernel:2.6.32", "", pinned)
    assert absent is not None
    assert "no otto.kmodcov.recipe label" in absent
    assert pinned in absent


def test_the_recipe_names_the_provision_column_of_its_build_image():
    images = load_recipe()["images"]
    assert images["kernel"] == f"otto-kmodcov-kernel:{images['kernel_column']}"


def test_provision_recipe_is_the_provision_scripts_hash_for_a_known_column():
    assert re.fullmatch(r"[0-9a-f]{64}", provision_recipe("2.6.32"))


def test_provision_recipe_refuses_an_unknown_column_with_the_scripts_words():
    with pytest.raises(BuildError, match=r"2\.6\.99 is not a column"):
        provision_recipe("2.6.99")


def test_sourcing_the_provision_script_never_runs_its_main(tmp_path):
    marker = tmp_path / "main-ran"
    stand_in = tmp_path / "provision.sh"
    stand_in.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'column_field() { [ "$1" = x ] && echo x; }\n'
        f"recipe_for() {{ printf '%064d\\n' 7; }}\n"
        f"main() {{ touch {marker}; }}\n"
        'if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then\n  main "$@"\nfi\n'
    )
    assert provision_recipe("x", stand_in) == "0" * 63 + "7"
    assert not marker.exists()


# --- the guest's system logger ---------------------------------------------------


def _syslogd_line(rcs: str) -> str:
    lines = [ln for ln in rcs.splitlines() if re.match(r"(/bin/busybox )?syslogd\b", ln)]
    assert len(lines) == 1, lines
    return lines[0]


def test_rcs_starts_syslogd_into_a_bounded_tmpfs_file_never_the_console(tmp_path):
    rcs = _members(tmp_path)["etc/init.d/rcS"]["data"].decode()
    line = _syslogd_line(rcs)
    assert "-C" not in line.split(), "1.35.0 has no shared-memory buffer; the file is the store"
    assert re.search(rf"-O {re.escape(SYSLOG_FILE)}\b", line)
    assert SYSLOG_FILE.startswith("/tmp/"), "tmpfs, mounted earlier in rcS"
    assert rcs.index("mount -t tmpfs tmpfs /tmp") < rcs.index(line)
    size = re.search(r"-s (\d+)\b", line)
    assert size is not None
    assert int(size.group(1)) == SYSLOG_ROTATE_KB > 0, "-s 0 turns rotation off: unbounded"
    assert re.search(r"-b 1\b", line)
    assert "/dev/console" not in line
    assert "-K" not in line.split()


def test_rcs_waits_for_the_log_socket_before_init_starts_the_login_services(tmp_path):
    members = _members(tmp_path)
    rcs = members["etc/init.d/rcS"]["data"].decode()
    after = rcs[rcs.index(_syslogd_line(rcs)) :]
    assert "-S /dev/log" in after, "syslogd forks before it binds /dev/log"
    inittab = members["etc/inittab"]["data"].decode().splitlines()
    # BusyBox init runs every sysinit entry to its end before any respawn entry.
    assert inittab[0] == "::sysinit:/bin/busybox sh /etc/init.d/rcS"
    assert not [ln for ln in inittab if "syslogd" in ln or "klogd" in ln]
    assert "klogd" not in rcs, "the kernel log stays on the serial console"


def test_the_rotation_bound_is_small_beside_the_guests_memory():
    # One live file plus one rotated copy in tmpfs: at most 1% of the 256 MB machine.
    memory_kb = int(MACHINE_OPTIONS[MACHINE_OPTIONS.index("-m") + 1]) * 1024
    assert memory_kb // 100 >= 2 * SYSLOG_ROTATE_KB


# --- logging in the way otto does ---------------------------------------------------


def _fake_login_server(password_seen: list, shell_reply: bytes = b"echoed\r\n"):
    """A telnetd that asks login:/Password:, then answers one command; records timings."""
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def clean(data: bytes, conn) -> bytes:
        out = bytearray()
        i = 0
        while i < len(data):
            if data[i] == 255 and i + 2 < len(data) and data[i + 1] in (251, 252, 253, 254):
                verb = 252 if data[i + 1] in (253, 254) else 254
                conn.sendall(bytes([255, verb, data[i + 2]]))
                i += 3
            else:
                out.append(data[i])
                i += 1
        return bytes(out)

    def read_line(conn) -> bytes:
        buf = b""
        while b"\n" not in buf and b"\r" not in buf:
            chunk = conn.recv(256)
            if not chunk:
                break
            buf += clean(chunk, conn)
        return buf

    def serve():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(b"guest login: ")
            read_line(conn)
            conn.sendall(b"Password: ")
            prompted = time.monotonic()
            line = read_line(conn)
            password_seen.append((line.strip(), time.monotonic() - prompted))
            conn.sendall(b"\r\n~ # ")
            read_line(conn)
            conn.sendall(shell_reply + b"~ # ")
            time.sleep(1)

    threading.Thread(target=serve, daemon=True).start()
    return port, srv


def test_the_smoke_logs_in_through_ottos_client_with_ottos_settle():
    import asyncio

    from otto.host.secret_wire import _PASSWORD_PROMPT_SETTLE
    from otto.host.telnet import TelnetClient

    seen: list = []
    port, srv = _fake_login_server(seen, b"LOGIN_0_42\r\n")

    async def go() -> str:
        session = OttoTelnet(port)
        assert isinstance(session.client, TelnetClient)
        await session.open(10)
        try:
            return await session.run("echo LOGIN_0_$((40 + 2))", "LOGIN_0_42", 10)
        finally:
            await session.close()

    try:
        assert "LOGIN_0_42" in asyncio.run(go())
    finally:
        srv.close()
    password, waited = seen[0]
    assert password == b"otto"
    assert waited >= _PASSWORD_PROMPT_SETTLE, "otto's settle runs between prompt and password"


def test_the_script_keeps_no_settle_of_its_own():
    import scripts.build_kmodcov_guest_images as script

    text = Path(script.__file__).read_text()
    assert "0.05" not in text, "the wait after Password: is otto's, imported, never copied"


def test_smoke_verdict_fails_without_a_running_system_logger():
    ok, reason = smoke_verdict({**_PASS, "syslog": "syslogd not running"})
    assert not ok
    assert "syslogd not running" in reason


def test_smoke_verdict_needs_the_system_logger_checked():
    bare = {k: v for k, v in _PASS.items() if k != "syslog"}
    ok, reason = smoke_verdict(bare)
    assert not ok
    assert "system logger" in reason


def test_logins_verdict_passes_only_when_every_login_reached_a_shell():
    assert logins_verdict(["ok"] * 150, 150) == (True, "150/150 telnet logins reached a shell")


def test_logins_verdict_names_the_first_login_that_failed():
    results = ["ok"] * 78 + ["TimeoutError: no shell"]
    ok, reason = logins_verdict(results, 150)
    assert not ok
    assert "login 79 of 150" in reason
    assert "TimeoutError: no shell" in reason
    assert "78 reached a shell" in reason


def test_logins_verdict_fails_a_run_that_stopped_short_without_a_failure():
    ok, reason = logins_verdict(["ok"] * 10, 150)
    assert not ok
    assert "10/150" in reason


def test_logins_verdict_counts_ssh_logins_when_asked():
    ok, reason = logins_verdict(["ok"] * 5, 5, ssh=["ok"] * 49 + ["FAILED: x"], ssh_count=50)
    assert not ok
    assert "ssh login 50 of 50" in reason
    assert logins_verdict(["ok"] * 5, 5, ssh=["ok"] * 50, ssh_count=50)[0]


def test_syslog_verdict_is_not_fooled_by_the_guest_echoing_the_command():
    # telnetd may echo the typed line: the command text alone must never read as a pass.
    from scripts.build_kmodcov_guest_images import _SYSLOG_CHECK, syslog_verdict

    assert syslog_verdict(_SYSLOG_CHECK + "\r\n0\r\nSYSLOG_42_END") == "syslogd not running"


def test_syslog_verdict_passes_on_the_guests_real_answers():
    from scripts.build_kmodcov_guest_images import _SYSLOG_CHECK, syslog_verdict

    ok = _SYSLOG_CHECK + "\r\nSYSLOGD_UP_42\r\n1\r\nREADBACK_OK_42\r\nSYSLOG_42_END"
    assert syslog_verdict(ok) == "ok"
    no_line = ok.replace("\r\n1\r\n", "\r\n0\r\n")
    assert syslog_verdict(no_line).startswith("no login line")
    assert syslog_verdict(ok.replace("READBACK_OK_42", "")).startswith("a logger line never")


def test_the_syslogd_check_finds_it_by_its_arguments_not_its_process_name():
    # rcS starts it as `/bin/busybox syslogd ...`: its process name is busybox, so pidof misses it.
    from scripts.build_kmodcov_guest_images import _SYSLOG_CHECK

    assert "pidof" not in _SYSLOG_CHECK
    assert "ps | grep -q '[s]yslogd'" in _SYSLOG_CHECK


_RUN_OK = {"telnet_ready_s": 3.0, "guest_up": True, "console_findings": []}


def test_logins_run_verdict_passes_a_clean_boot():
    assert logins_run_verdict(_RUN_OK, ["ok"] * 3, 3) == (
        True,
        "3/3 telnet logins reached a shell",
    )


def test_logins_run_verdict_fails_a_boot_that_stopped_offered_nothing_or_complained():
    assert (
        "stopped: OSError" in logins_run_verdict({**_RUN_OK, "error": "OSError: x"}, ["ok"], 1)[1]
    )
    assert "offered no login" in logins_run_verdict({**_RUN_OK, "telnet_ready_s": None}, [], 1)[1]
    assert "Oops" in logins_run_verdict({**_RUN_OK, "console_findings": ["Oops"]}, ["ok"], 1)[1]
    assert "OTTO_GUEST_UP" in logins_run_verdict({**_RUN_OK, "guest_up": False}, ["ok"], 1)[1]


def _scripted_telnetd(script: "list[bytes]"):
    """A telnetd that sends each chunk after reading one line, then goes quiet."""
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        conn, _ = srv.accept()
        with conn:
            for i, chunk in enumerate(script):
                if i:
                    got = b""
                    while b"\n" not in got and b"\r" not in got:
                        data = conn.recv(256)
                        if not data:
                            return
                        got += bytes(b for b in data if b < 128)
                conn.sendall(chunk)
            time.sleep(5)

    threading.Thread(target=serve, daemon=True).start()
    return port, srv


def _failed_open(script: "list[bytes]") -> str:
    import asyncio

    from scripts.build_kmodcov_guest_images import TelnetStageError

    port, srv = _scripted_telnetd(script)

    async def go() -> str:
        session = OttoTelnet(port)
        try:
            await session.open(2)
        except TelnetStageError as exc:
            return f"{exc}\nTRANSCRIPT:{session.transcript()}"
        finally:
            await session.close()
        return "logged in"

    try:
        return asyncio.run(go())
    finally:
        srv.close()


def test_a_login_with_no_shell_names_the_stage_and_keeps_the_bytes():
    # The lost-password signature: the password is echoed and no prompt follows.
    out = _failed_open([b"guest login: ", b"Password: ", b"otto\r\n"])
    assert "telnet shell prompt failed (TimeoutError" in out
    assert "Password: " in out
    assert "otto\\r\\n" in out.split("TRANSCRIPT:")[0], "the bytes are in the error itself"
    assert out.split("TRANSCRIPT:")[1].endswith("otto\r\n")


def test_a_guest_that_never_asks_for_a_login_names_that_stage():
    out = _failed_open([b"banner only\r\n"])
    assert "telnet login prompt failed" in out
    assert "banner only" in out


def test_a_guest_that_never_asks_for_the_password_names_that_stage():
    out = _failed_open([b"guest login: ", b"\r\n"])
    assert "telnet password prompt failed" in out


def test_a_command_with_no_answer_names_the_command_and_keeps_the_bytes():
    import asyncio

    from scripts.build_kmodcov_guest_images import TelnetStageError

    port, srv = _scripted_telnetd([b"guest login: ", b"Password: ", b"\r\n~ # ", b"half an answ"])

    async def go() -> str:
        session = OttoTelnet(port)
        await session.open(5)
        try:
            await session.run("echo X_$((40 + 2))", "X_42", 1)
        except TelnetStageError as exc:
            return f"{exc}\nTRANSCRIPT:{session.transcript()}"
        finally:
            await session.close()
        return "answered"

    try:
        out = asyncio.run(go())
    finally:
        srv.close()
    assert "telnet command 'echo X_$((40 + 2))' failed (TimeoutError" in out
    assert "half an answ" in out.split("TRANSCRIPT:")[0]
    assert out.split("TRANSCRIPT:")[1].endswith("half an answ")


@pytest.mark.parametrize(
    ("line", "marker"),
    [
        ("Badness in local_bh_enable at kernel/softirq.c:140", "Badness in"),
        ("scheduling while atomic: swapper/0x00000002/1", "scheduling while atomic"),
        ("Kernel BUG at mm/slab:2794", "Kernel BUG at"),
        (
            "Debug: sleeping function called from invalid context at mm/slab.c:2063",
            "sleeping function called from invalid context",
        ),
        ("general protection fault: 0000 [#1] SMP", "general protection fault"),
        (
            "Unable to handle kernel NULL pointer dereference at 0000000000000008",
            "Unable to handle kernel",
        ),
    ],
)
def test_console_findings_see_what_the_old_kernels_print(line, marker):
    assert console_findings(f"<4>[    1.2] {line}\nOTTO_GUEST_UP\n") == [marker]


def test_console_findings_ignore_the_debugobjects_boot_summary():
    assert console_findings("ODEBUG: 0 of 0 active objects replaced\nOTTO_GUEST_UP\n") == []


def test_the_smoke_and_the_guest_tests_share_one_fault_list():
    import scripts.build_kmodcov_guest_images as build_module
    from tests._fixtures.kmodcov_kernel_log import KERNEL_FAULT_MARKERS

    for marker in KERNEL_FAULT_MARKERS:
        assert marker in build_module._BAD_CONSOLE.pattern, marker


@pytest.mark.parametrize(
    ("console", "marker"),
    [
        ("Starting dropbeBUG: soft lockup detected on CPU#0!\n", "BUG:"),
        ("insmod x.koUnknown relocation: 4\n", "Unknown relocation"),
    ],
)
def test_a_marker_spliced_onto_user_text_is_still_a_finding(console, marker):
    """On 2.6.16's serial line kernel text lands mid-line, glued to what userland printed."""
    assert console_findings(console) == [marker]
