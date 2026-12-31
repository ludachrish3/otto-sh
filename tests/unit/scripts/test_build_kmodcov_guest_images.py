"""Unit guards for the kmodcov guest image builder.

Everything here runs unprivileged on the dev VM: the recipe and its
configuration fragments are read as committed, and the initramfs is built
from FAKE busybox and dropbear binaries (its shaping does not depend on
what the binaries are). The kernel builds and the QEMU smoke boot are the
builder's own `build` and `smoke` subcommands, run by hand.
"""

import gzip
import hashlib
import json
import re
import time
from pathlib import Path

import pytest

import scripts.build_kmodcov_guest_images as builder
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
    TreeRules,
    _make,
    _trimmed_tree,
    apply_frag,
    build_column,
    build_env,
    build_image_name,
    build_initramfs_bytes,
    column_unready,
    config_violations,
    console_findings,
    deterministic_tar_xz,
    effective_config,
    fetch,
    frag_lines,
    host_cc,
    image_pin_mismatch,
    kernel_cmdline,
    kernel_frags,
    load_recipe,
    logins_run_verdict,
    logins_verdict,
    machine_options,
    make_vars,
    missing_symbols,
    normalise_config_stamp,
    provision_recipe,
    release_pattern,
    release_refusal,
    required_lost,
    required_symbols,
    smoke_module_command,
    smoke_verdict,
    source_record,
    stamp_paths,
    symvers_problems,
    telnet_login_ready,
    tree_refusal,
    tree_rules,
    uname_release,
    verify_sha256,
    versioned,
)
from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_guests import guest_ids, kernel_entry, word_of_entry
from tests._fixtures.kmodcov_kernel_log import markers_pattern

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

_FIVE = ["kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64"]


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


def test_recipe_pins_every_source():
    recipe = load_recipe()
    for gid, kernel in recipe["kernels"].items():
        assert re.fullmatch(r"[0-9a-f]{64}", kernel["source"]["sha256"]), gid
        assert kernel["source"]["url"].startswith("https://"), gid
        assert kernel["arch"] in ("x86_64", "i386"), gid
        for patch in kernel["patches"]:
            assert (RECIPE_DIR / "patches" / patch).is_file(), (gid, patch)
        for frag in kernel["frags"]:
            assert (RECIPE_DIR / "config" / frag).is_file(), (gid, frag)
        for variant in kernel.get("variants", {}).values():
            for frag in variant.get("frags", []):
                assert (RECIPE_DIR / "config" / frag).is_file(), (gid, frag)
    for gid in _FIVE:
        kernel = recipe["kernels"][gid]
        assert kernel["cc"] == ("gcc-4.7 -m32" if kernel["arch"] == "i386" else "gcc-4.7"), gid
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


@pytest.mark.parametrize("gid", [g for g in GUEST_IDS if not g.endswith("-plain")])
def test_every_non_plain_id_has_exactly_one_debug_frag(gid):
    frags = kernel_entry(load_recipe(), gid)["frags"]
    assert len([f for f in frags if f.startswith("debug-")]) == 1, frags
    assert "plain.frag" not in frags


@pytest.mark.parametrize("gid", _FIVE)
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


def _no_network(monkeypatch):
    import urllib.request

    def refuse(*_a, **_k):
        raise AssertionError("a network call under OTTO_KMODCOV_NO_PULL=1")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(builder, "busybox_binary", refuse)


def test_a_mirror_only_build_refuses_an_input_the_mirror_lacks(tmp_path, monkeypatch):
    """An inputs mirror that is consistent with its pins but lacks one kernel tarball."""
    _no_network(monkeypatch)
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    recipe = load_recipe()
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    sources = [recipe["kernels"][g]["source"] for g in ("kg44-64", "kg54-64")]
    # The other tarball is in the mirror; only its pin is read, so a stand-in under a
    # sha256 of its own bytes is as consistent as the real file.
    (mirror / "stand-in.tar.xz").write_bytes(b"other")
    present = {"url": "https://example.invalid/stand-in.tar.xz", "sha256": _sha(b"other")}
    assert fetch(present, tmp_path / "cache", [mirror]) == mirror / "stand-in.tar.xz"
    with pytest.raises(builder.MirrorOnlyError, match="OTTO_KMODCOV_NO_PULL=1 refuses"):
        fetch(sources[0], tmp_path / "cache", [mirror])
    # A copy whose bytes are not the pinned ones is refused the same way, not replaced.
    (mirror / "linux-5.4.302.tar.xz").write_bytes(b"not the tarball")
    with pytest.raises(builder.MirrorOnlyError, match=re.escape("linux-5.4.302.tar.xz")):
        fetch(sources[1], tmp_path / "cache", [mirror])
    assert not (tmp_path / "cache").exists()


def test_a_mirror_only_build_ignores_a_matching_copy_in_its_download_cache(tmp_path, monkeypatch):
    """A tarball left in the cache must not let a build pass against an incomplete mirror."""
    _no_network(monkeypatch)
    entry = {"url": "https://example.invalid/linux.tar.xz", "sha256": _sha(b"tarball")}
    cache, mirror = tmp_path / "cache", tmp_path / "mirror"
    cache.mkdir()
    mirror.mkdir()
    (cache / "linux.tar.xz").write_bytes(b"tarball")
    monkeypatch.delenv("OTTO_KMODCOV_NO_PULL", raising=False)
    assert fetch(entry, cache, [mirror]) == cache / "linux.tar.xz"
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    with pytest.raises(builder.MirrorOnlyError, match=re.escape(str(mirror))):
        fetch(entry, cache, [mirror])


# Each Alpine image is pinned by both identities docker may report for the same loaded tarball:
# the manifest (list) digest, which the containerd image store gives as the image ID, and the
# config digest (the tarball's manifest.json Config), which the classic store gives.
_DROPBEAR_IDS = {
    "dropbear-64": [
        "sha256:66952b313e51c3bd1987d7c4ddf5dba9bc0fb6e524eed2448fa660246b3e76ec",
        "sha256:f80194ae2e0ccf0f098baa6b981396dfbffb16e6476164af72158577a7de2dd9",
    ],
    "dropbear-32": [
        "sha256:5549962c7e629fe49e644fc91046b906bb494cea9c000d8a6621cb2b3456c77b",
        "sha256:007874110cdbdc9c23a735b5dbf65340406f19966af6e526f1308e2044f85714",
    ],
}


def _recording_docker(monkeypatch, answers: "dict[str, str]") -> "list[list[str]]":
    """A docker that records each call; ``image inspect`` prints *answers*' ID or fails."""
    import subprocess

    calls: "list[list[str]]" = []

    def run(args, **_k):
        calls.append(list(args))
        if args[:3] == ["docker", "image", "inspect"]:
            got = answers.get(args[-1])
            return subprocess.CompletedProcess(args, 0 if got else 1, got and got + "\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(builder.subprocess, "run", run)
    return calls


def _inspect(image_id: str) -> "list[str]":
    return ["docker", "image", "inspect", "--format", "{{.Id}}", image_id]


def test_the_recipe_pins_each_dropbear_image_by_both_identities():
    assert load_recipe()["images"]["dropbear_image_ids"] == _DROPBEAR_IDS


@pytest.mark.parametrize("word", ["64", "32"])
def test_a_containerd_store_id_is_accepted(monkeypatch, word):
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    manifest, _config = _DROPBEAR_IDS[f"dropbear-{word}"]
    calls = _recording_docker(monkeypatch, {manifest: manifest})
    assert builder.dropbear_image(word, load_recipe()) == manifest
    assert calls == [_inspect(manifest)]


@pytest.mark.parametrize("word", ["64", "32"])
def test_a_classic_store_id_is_accepted(monkeypatch, word):
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    manifest, config = _DROPBEAR_IDS[f"dropbear-{word}"]
    calls = _recording_docker(monkeypatch, {config: config})
    assert builder.dropbear_image(word, load_recipe()) == config
    assert calls == [_inspect(manifest), _inspect(config)]


def test_an_image_with_neither_pinned_id_is_refused_naming_both(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    manifest, config = _DROPBEAR_IDS["dropbear-64"]
    other = "sha256:" + "1" * 64
    calls = _recording_docker(monkeypatch, {manifest: other, config: other})
    with pytest.raises(builder.MirrorOnlyError) as err:
        builder.dropbear_image("64", load_recipe())
    for named in (manifest, config, other):
        assert named in str(err.value)
    assert all(c[:2] != ["docker", "run"] and "pull" not in c for c in calls)


def test_an_absent_image_with_pulling_off_is_refused(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    manifest, config = _DROPBEAR_IDS["dropbear-64"]
    calls = _recording_docker(monkeypatch, {})
    with pytest.raises(builder.MirrorOnlyError, match="not loaded") as err:
        builder.dropbear_image("64", load_recipe())
    for named in (manifest, config):
        assert named in str(err.value)
    assert calls == [_inspect(manifest), _inspect(config)]


@pytest.mark.parametrize(
    "pinned", ["TO-FETCH", ["sha256:" + "a" * 64], ["sha256:" + "a" * 64, "TO-FETCH"], []]
)
def test_a_mirror_only_dropbear_image_with_no_pinned_id_is_refused(monkeypatch, pinned):
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    calls = _recording_docker(monkeypatch, {})
    recipe = load_recipe()
    recipe["images"]["dropbear_image_ids"] = {"dropbear-64": pinned}
    with pytest.raises(builder.MirrorOnlyError, match="dropbear-64: no pinned image ID"):
        builder.dropbear_image("64", recipe)
    assert calls == []


def test_without_the_switch_dropbear_runs_by_its_recipe_name(monkeypatch):
    monkeypatch.delenv("OTTO_KMODCOV_NO_PULL", raising=False)
    calls = _recording_docker(monkeypatch, {})
    recipe = load_recipe()
    assert builder.dropbear_image("32", recipe) == recipe["images"]["dropbear-32"]
    assert calls == []


def _inspected_as(monkeypatch, image: str, image_id: str) -> None:
    """Make docker report *image_id* for *image*, and refuse to inspect any other."""
    import subprocess

    def run(args, **kwargs):
        assert args == ["docker", "image", "inspect", "--format", "{{json .}}", image]
        return subprocess.CompletedProcess(args, 0, json.dumps({"Id": image_id}), "")

    monkeypatch.setattr(builder.subprocess, "run", run)


def test_a_record_of_an_image_run_by_id_keeps_the_recipe_name(monkeypatch):
    image_id = _DROPBEAR_IDS["dropbear-64"][0]
    _inspected_as(monkeypatch, image_id, image_id)
    name = load_recipe()["images"]["dropbear-64"]
    assert builder.image_record(image_id, name) == {
        "image": name,
        "id": image_id,
        "recipe_label": "",
    }


@pytest.mark.parametrize("word", ["64", "32"])
def test_the_first_pinned_id_is_the_digest_in_the_recipe_name(word):
    recipe = load_recipe()
    manifest = recipe["images"]["dropbear_image_ids"][f"dropbear-{word}"][0]
    assert recipe["images"][f"dropbear-{word}"].endswith("@" + manifest)


@pytest.mark.parametrize("word", ["64", "32"])
@pytest.mark.parametrize("store", [0, 1], ids=["containerd", "classic"])
def test_a_pinned_image_is_recorded_by_its_manifest_digest_on_either_store(
    monkeypatch, word, store
):
    pinned = _DROPBEAR_IDS[f"dropbear-{word}"]
    _inspected_as(monkeypatch, pinned[store], pinned[store])
    name = load_recipe()["images"][f"dropbear-{word}"]
    assert builder.image_record(pinned[store], name, pinned=pinned) == {
        "image": name,
        "id": pinned[0],
        "recipe_label": "",
    }


_LOCAL_ID = "sha256:" + "1" * 64


@pytest.mark.parametrize(
    "pinned",
    [
        None,
        "TO-FETCH",
        _LOCAL_ID,
        [],
        ["sha256:" + "a" * 64] * 2,
        ["TO-FETCH", _LOCAL_ID],
        ["sha256:" + "a" * 64, "sha256:" + "b" * 64, _LOCAL_ID],
    ],
)
def test_an_image_outside_a_pinned_pair_is_recorded_by_its_local_id(monkeypatch, pinned):
    _inspected_as(monkeypatch, "some-image", _LOCAL_ID)
    assert builder.image_record("some-image", pinned=pinned)["id"] == _LOCAL_ID


# sha256 of userland.json in the published userland-source-<w>.tar.xz.
_PUBLISHED_USERLAND_JSON = {
    "32": "e4f430400fa0d9817447d644135d1f34fb8c0afeabf0bbeb47e64703eb23a813",
    "64": "d8f6346e05e4e7b93417ed50358eff33a6f2eedaa8ceba66d431dc90abed1c9c",
}


@pytest.mark.parametrize("word", ["64", "32"])
@pytest.mark.parametrize("store", [0, 1], ids=["containerd", "classic"])
@pytest.mark.parametrize("mirror_only", [True, False], ids=["no-pull", "pulling"])
def test_the_userland_record_is_the_published_bytes_on_either_store(
    monkeypatch, tmp_path, word, store, mirror_only
):
    # The published records were built where docker reports the manifest digest; a
    # rebuild where it reports the config digest must write the same userland.json.
    import subprocess

    recipe = load_recipe()
    local = _DROPBEAR_IDS[f"dropbear-{word}"][store]
    known = {local, recipe["images"][f"dropbear-{word}"]}
    if mirror_only:
        monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    else:
        monkeypatch.delenv("OTTO_KMODCOV_NO_PULL", raising=False)

    def run(args, **kwargs):
        assert args[:4] == ["docker", "image", "inspect", "--format"]
        fmt, image = args[4:]
        if image not in known:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        text = local if fmt == "{{.Id}}" else json.dumps({"Id": local})
        return subprocess.CompletedProcess(args, 0, text, "")

    a_file = tmp_path / "input"
    a_file.write_bytes(b"input")
    written = {}

    def tar(root, dest, arcname):
        written[arcname] = (root / "userland.json").read_bytes()
        return dest

    monkeypatch.setattr(builder.subprocess, "run", run)
    monkeypatch.setattr(builder, "select_busybox", lambda release, search: a_file)
    monkeypatch.setattr(builder, "mirror_input", lambda path, out, name: None)
    monkeypatch.setattr(builder, "_dropbear", lambda *a: (a_file, a_file))
    monkeypatch.setattr(builder, "build_initramfs_bytes", lambda *a: b"initramfs")
    monkeypatch.setattr(builder, "fetch", lambda entry, cache, search: a_file)
    monkeypatch.setattr(builder, "deterministic_tar_xz", tar)
    out = tmp_path / "out"
    out.mkdir()
    builder.build_userland(word, recipe, out, tmp_path / "work", tmp_path / "cache", [])
    assert {k: _sha(v) for k, v in written.items()} == {
        f"userland-source-{word}": _PUBLISHED_USERLAND_JSON[word]
    }


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("case", ["missing", "mismatched", "unpinned"])
def test_a_mirror_only_build_never_falls_back_for_busybox(tmp_path, monkeypatch, case):
    import dataclasses

    from tests._fixtures.busybox import BUSYBOX_MATRIX

    _no_network(monkeypatch)
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    release = BUSYBOX_MATRIX[0]
    if case == "unpinned":
        release = dataclasses.replace(release, version="0.0.0")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    if case != "missing":
        (mirror / release.filename).write_bytes(b"not busybox")
    with pytest.raises(builder.MirrorOnlyError, match=re.escape(release.filename)):
        builder.select_busybox(release, [mirror])


def test_without_the_switch_busybox_still_falls_back_to_its_cache(tmp_path, monkeypatch):
    from tests._fixtures.busybox import BUSYBOX_MATRIX

    monkeypatch.delenv("OTTO_KMODCOV_NO_PULL", raising=False)
    monkeypatch.setattr(builder, "busybox_binary", lambda release: tmp_path / "cached")
    assert builder.select_busybox(BUSYBOX_MATRIX[0], [tmp_path]) == tmp_path / "cached"


@pytest.mark.parametrize(("switch", "pull"), [("1", ["--pull", "never"]), (None, [])])
def test_every_docker_run_passes_pull_never_when_mirror_only(tmp_path, monkeypatch, switch, pull):
    import subprocess

    if switch:
        monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", switch)
    else:
        monkeypatch.delenv("OTTO_KMODCOV_NO_PULL", raising=False)
    seen = []
    monkeypatch.setattr(
        builder.subprocess,
        "run",
        lambda args, **k: seen.append(args) or subprocess.CompletedProcess(args, 0),
    )
    assert builder._docker("alpine@sha256:" + "0" * 64, {}, "true", tmp_path / "log") == 0
    (args,) = seen
    assert args[:7] == ["docker", "run", "--rm", "--platform", "linux/amd64", "--hostname", "otto"]
    if pull:
        assert args[7:9] == ["--pull", "never"]
    else:
        assert "--pull" not in args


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
            # Stamped before the prompt goes out: the client may have it, and be
            # waiting already, before this thread runs again after the send.
            prompted = time.monotonic()
            conn.sendall(b"Password: ")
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


# --- the 2.6 guests do not move ---

_GCC47 = (
    "make -C /work/src O=/work/o ARCH={arch} {cc} HOSTCC=gcc-4.7 "
    "'HOSTCFLAGS_gen_init_cpio.o=-include /otto-shims/fixed_time.h -DOTTO_EPOCH=1796947200'"
)
_CC = {"x86_64": "CC=gcc-4.7", "i386": "'CC=gcc-4.7 -m32'"}
_ARCH = {
    "kg2616-64": "x86_64",
    "kg2616-32": "i386",
    "kg2625-64": "x86_64",
    "kg2625-32": "i386",
    "kg2632-64": "x86_64",
}
GOLDEN_MAKE = {g: _GCC47.format(arch=a, cc=_CC[a]) for g, a in _ARCH.items()}
GOLDEN_SMOKE_MAKE = {
    g: f"make -C /work/{g}-buildtree M=/work/mod ARCH={a} {_CC[a]} HOSTCC=gcc-4.7 modules"
    for g, a in _ARCH.items()
}
GOLDEN_CMDLINE = {
    g: (
        "console=ttyS0 panic=1 otto.ip=10.0.2.15 otto.mask=255.255.255.0 "
        f"otto.gw=10.0.2.2 otto.host={g}"
    )
    for g in _ARCH
}
GOLDEN_STAMPED = [".config", "include/linux/autoconf.h", "include/config/auto.conf"]
GOLDEN_BUILD_IMAGE = {
    "image": "otto-kmodcov-kernel:2.6.32",
    "id": "sha256:" + "0" * 64,
    "recipe_label": "1" * 64,
}
GOLDEN_RECORD_SHA = {
    "kg2616-64": "334bc92419a5fd588e223ec64d51098b9485c508ebf17acbcde092f0b9ca9cc9",
    "kg2616-32": "8235709356becc01af05565edcfbf00d1a1903ee9cdc04d829c2a435bfb6dad2",
    "kg2625-64": "b63f36569d7a9415fccd564b77c7eb4892bf01b203a79bce53d2ee9bc1813337",
    "kg2625-32": "2adb74fecbcb8c2465db00f3adcea748f20dc2577edbc50985f03b620673bcaf",
    "kg2632-64": "b75b7087b5e0de65b5d61429cf749aaa100583605238943a32fa4e94345d6ec7",
}
GOLDEN_TREE: list[list[str]] = [
    [".config", "f", "c869324314ac701893ffa12d9d4ed1e21bd985065b67748ddc76cadb4647bef4", "0o644"],
    ["Makefile", "f", "e809bcafc411687bb68e4e1fec8abb2ea2e761cfaaf8d179df3d9b9e8fdc18e8", "0o644"],
    [
        "Module.symvers",
        "f",
        "3f1041104bca10f953c62bcc9ae54576d5d5e75023a939ec0fad59d646c2141f",
        "0o644",
    ],
    [
        "arch/x86/Makefile",
        "f",
        "7fcb87333c9a714c975fb52d1563604c4a8dec044495e06edc5b540904743a27",
        "0o644",
    ],
    [
        "arch/x86/Makefile_32.cpu",
        "f",
        "89d949c3a9b2c4bc145d51d09f26cfa2ac27b1819f4ac05fe7d2c5164387a7cd",
        "0o644",
    ],
    [
        "arch/x86/include/asm/d.h",
        "f",
        "373bf01c6f51c699cc7a744615a5c79a3f988dfbca94e1de6e0d27ab4009ca51",
        "0o644",
    ],
    [
        "arch/x86/include/generated/asm/g.h",
        "f",
        "6d01ac3b93523ac01176a9907a1b0bbdfbceef700fbc29e9868e26986a7ad5b6",
        "0o644",
    ],
    [
        "drivers/Kconfig",
        "f",
        "64bff385b9dcdaee8fc10ae85be8af7dc3c9f76b7ce0d4ffe1cd881fa19650e8",
        "0o644",
    ],
    # Dangling: the fake source tree has no include/asm-x86_64 to keep; today's builder
    # writes this relative link anyway, and it is pinned on purpose.
    ["include/asm", "l", "asm-x86_64", ""],
    [
        "include/config/auto.conf",
        "f",
        "c6ee64e10fa2c538f6e1701ba7ed7d349087e60aaa4b6901de6899c28fdb1e2f",
        "0o644",
    ],
    [
        "include/generated/autoconf.h",
        "f",
        "2ae6f93d6bd7c59169893648ab823fb5a64d8f2b73d1e8de60a652a4d8e3f3e3",
        "0o644",
    ],
    [
        "include/linux/a.h",
        "f",
        "c678d54bcbf41a4a76df5f371c2a5c72b83f76c7f735adfe1df2828dc8c9b95c",
        "0o644",
    ],
    [
        "include/linux/autoconf.h",
        "f",
        "73aacf7aec942f927a64c0cbbbd68ca8ff71a8730588654934606ac6bd004b50",
        "0o644",
    ],
    [
        "scripts/kallsyms",
        "f",
        "c5a04f2a7b57011989b969a5a523a3a54d0270720149e0a30e0efa962fd375a4",
        "0o755",
    ],
    [
        "scripts/mod/modpost",
        "f",
        "737d65b96670fa056d7aed582027e62163b0b74dd71b05105f7ccfa76eeddc89",
        "0o755",
    ],
    [
        "scripts/mod/modpost.c",
        "f",
        "ac2b2d0ac765ae1f32c2a9d243df72b4c05f69291f6a0f7bff61277e2e78b1fb",
        "0o644",
    ],
    [
        "scripts/module.lds",
        "f",
        "ab6ec5e122afde5cf56eb9f96bff155472adc166b22907a624deebd10f7af3c8",
        "0o644",
    ],
    [
        "tools/objtool/objtool",
        "f",
        "3fc2f72a5d03b7ad44bf6d308f6cb33e6d8044ad61201f210c2c6849fc94ac1e",
        "0o755",
    ],
]


def _record_text(gid: str, recipe: dict) -> str:
    # The first landing's entries had no variants; a 2.6 entry's only variant, plain,
    # replaces every list and so stays out of the base's record.
    kernel = {k: v for k, v in recipe["kernels"][gid].items() if k != "variants"}
    build_image = GOLDEN_BUILD_IMAGE
    return (
        json.dumps(
            {
                "id": gid,
                "kernel": kernel,
                "build_env": recipe["build_env"],
                "build_image": build_image,
                "kernel_image_pins": recipe["images"]["kernel_pins"],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def _fake_tree(root: Path) -> None:
    src, o = root / "src", root / "o"
    files = {
        src: [
            ("Makefile", 0o644),
            ("scripts/mod/modpost.c", 0o644),
            ("scripts/kallsyms", 0o755),
            ("include/linux/a.h", 0o644),
            ("include/asm-x86_64/b.h", 0o644),
            ("include/asm-arm/c.h", 0o644),
            ("arch/x86/include/asm/d.h", 0o644),
            ("arch/x86/Makefile", 0o644),
            ("arch/x86/Makefile_32.cpu", 0o644),
            ("arch/x86/kernel/e.c", 0o644),
            ("drivers/f.c", 0o644),
            ("drivers/Kconfig", 0o644),
        ],
        o: [
            (".config", 0o644),
            (".config.old", 0o644),
            ("Makefile", 0o644),
            ("vmlinux", 0o644),
            ("Module.symvers", 0o644),
            ("include/linux/autoconf.h", 0o644),
            ("include/config/auto.conf", 0o644),
            ("include2/asm", 0o644),
            ("scripts/mod/modpost", 0o755),
            ("scripts/mod/modpost.o", 0o644),
            ("scripts/basic/.fixdep.cmd", 0o644),
            ("scripts/module.lds", 0o644),
            ("arch/x86/kernel/vmlinux.lds", 0o644),
            ("arch/x86/include/generated/asm/g.h", 0o644),
            ("include/generated/autoconf.h", 0o644),
            ("tools/objtool/objtool", 0o755),
            ("tools/objtool/check.o", 0o644),
            ("arch/x86/boot/bzImage", 0o644),
            ("kernel/h.o", 0o644),
        ],
    }
    for base, entries in files.items():
        for rel, mode in entries:
            path = base / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"{base.name}:{rel}\n".encode())
            path.chmod(mode)
    (o / "include" / "asm").symlink_to("/work/src/include/asm-x86_64")


def _tree_listing(root: Path) -> list[list[str]]:
    rows = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            rows.append([rel, "l", str(path.readlink()), ""])
        elif path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            rows.append([rel, "f", digest, oct(path.stat().st_mode & 0o7777)])
    return sorted(rows)


@pytest.mark.parametrize("gid", _FIVE)
def test_the_make_line_of_a_2_6_guest_does_not_move(gid):
    recipe = load_recipe()
    assert _make(recipe["kernels"][gid], recipe) == GOLDEN_MAKE[gid]


@pytest.mark.parametrize("gid", _FIVE)
def test_the_source_record_of_a_2_6_guest_does_not_move(gid):
    record = _record_text(gid, load_recipe())
    assert hashlib.sha256(record.encode()).hexdigest() == GOLDEN_RECORD_SHA[gid]


@pytest.mark.parametrize("gid", _FIVE)
def test_the_2_6_entries_carry_only_these_keys(gid):
    keys = {"version", "source", "arch", "cc", "patches", "frags", "checks", "check_notes"}
    if not gid.startswith("kg2616-"):
        keys.add("required")  # the fault injection every debug guest from 2.6.25 is built with
    assert set(load_recipe()["kernels"][gid]) == keys | {"variants"}
    assert list(load_recipe()["kernels"][gid]["variants"]) == ["plain"]


def test_the_smoke_machine_is_still_256_mb_two_sockets():
    assert MACHINE_OPTIONS == (
        "-m",
        "256",
        "-smp",
        "2,sockets=2,cores=1,threads=1",
        "-nographic",
        "-no-reboot",
    )


def test_the_builder_boots_the_machine_the_fetch_helper_describes():
    """One description: the smoke and test1's ``run.sh`` read the same objects."""
    assert builder.MACHINE_OPTIONS is kmodcov_guests.MACHINE_OPTIONS
    assert builder.machine_options is kmodcov_guests.machine_options
    assert builder.kernel_cmdline is kmodcov_guests.kernel_cmdline
    assert builder.GUEST_NIC == kmodcov_guests.GUEST_NIC


def test_the_trimmed_tree_of_a_2_6_shape_does_not_move(tmp_path):
    _fake_tree(tmp_path)
    _trimmed_tree(tmp_path / "src", tmp_path / "o", "x86", tmp_path / "out")
    assert _tree_listing(tmp_path / "out") == GOLDEN_TREE


def _fake_old_tree(root: Path, arch_dir: str) -> None:
    """A pre-``arch/x86`` (2.6.16) source and O= tree, with source-side symlinks."""
    src, o = root / "src", root / "o"
    files = {
        src: [
            ("Makefile", 0o644),
            ("scripts/Makefile.build", 0o644),
            ("scripts/kconfig/conf.c", 0o644),
            ("include/linux/a.h", 0o644),
            ("include/asm-x86_64/b.h", 0o644),
            ("include/asm-i386/c.h", 0o644),
            ("include/asm-arm/d.h", 0o644),
            ("include/asm-generic/e.h", 0o644),
            ("arch/x86_64/Makefile", 0o644),
            ("arch/x86_64/Kconfig", 0o644),
            ("arch/x86_64/kernel/f.c", 0o644),
            ("arch/i386/Makefile", 0o644),
            ("arch/i386/Kconfig.cpu", 0o644),
            ("arch/i386/kernel/g.c", 0o644),
            ("drivers/Kconfig", 0o644),
            ("drivers/h.c", 0o644),
        ],
        o: [
            (".config", 0o644),
            ("Makefile", 0o644),
            ("Module.symvers", 0o644),
            ("include/linux/autoconf.h", 0o644),
            ("include/config/auto.conf", 0o644),
            (f"arch/{arch_dir}/kernel/asm-offsets.s", 0o644),
            (f"arch/{arch_dir}/kernel/vmlinux.lds", 0o644),
            (f"arch/{arch_dir}/Makefile", 0o644),
            ("scripts/mod/modpost", 0o755),
            ("scripts/kconfig/conf.o", 0o644),
        ],
    }
    for base, entries in files.items():
        for rel, mode in entries:
            path = base / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"{base.name}:{rel}\n".encode())
            path.chmod(mode)
    (src / "include" / "asm-x86_64" / "link.h").symlink_to("b.h")
    (src / "include" / "asm-arm" / "link.h").symlink_to("d.h")
    (src / "include" / "asm").symlink_to("asm-arm")
    asm = "asm-x86_64" if arch_dir == "x86_64" else "asm-i386"
    (o / "include" / "asm").symlink_to(f"/work/src/include/{asm}")


def _file_row(side: str, rel: str, mode: str = "0o644") -> "list[str]":
    """The listing row of *rel* copied from *side* (``src`` or ``o``) of a fake tree."""
    return [rel, "f", hashlib.sha256(f"{side}:{rel}\n".encode()).hexdigest(), mode]


_GOLDEN_OLD_COMMON = [
    _file_row("o", ".config"),
    _file_row("src", "Makefile"),
    _file_row("o", "Module.symvers"),
    _file_row("src", "arch/i386/Kconfig.cpu"),
    _file_row("src", "arch/x86_64/Kconfig"),
    _file_row("src", "drivers/Kconfig"),
    _file_row("src", "include/asm-generic/e.h"),
    _file_row("src", "include/asm-i386/c.h"),
    _file_row("o", "include/config/auto.conf"),
    _file_row("src", "include/linux/a.h"),
    _file_row("o", "include/linux/autoconf.h"),
    _file_row("src", "scripts/Makefile.build"),
    _file_row("src", "scripts/kconfig/conf.c"),
    _file_row("o", "scripts/mod/modpost", "0o755"),
]
GOLDEN_OLD_TREE = {
    "x86_64": sorted(
        [
            *_GOLDEN_OLD_COMMON,
            _file_row("src", "arch/i386/Makefile"),
            _file_row("o", "arch/x86_64/Makefile"),
            ["include/asm", "l", "asm-x86_64", ""],
            _file_row("src", "include/asm-x86_64/b.h"),
            ["include/asm-x86_64/link.h", "l", "b.h", ""],
        ]
    ),
    "i386": sorted(
        [
            *_GOLDEN_OLD_COMMON,
            _file_row("o", "arch/i386/Makefile"),
            _file_row("src", "arch/x86_64/Makefile"),
            ["include/asm", "l", "asm-i386", ""],
        ]
    ),
}


@pytest.mark.parametrize("arch_dir", ["x86_64", "i386"])
def test_the_trimmed_tree_of_a_pre_arch_x86_shape_does_not_move(tmp_path, arch_dir):
    _fake_old_tree(tmp_path, arch_dir)
    _trimmed_tree(tmp_path / "src", tmp_path / "o", arch_dir, tmp_path / "out")
    assert _tree_listing(tmp_path / "out") == GOLDEN_OLD_TREE[arch_dir]


_SYNTH = {
    "kernels": {
        "kgA-64": {
            "version": "9.9.9",
            "source": {"url": "https://x/a.tar.xz", "sha256": "0" * 64},
            "arch": "x86_64",
            "cc": "gcc",
            "hostcc": "gcc",
            "patches": [],
            "frags": ["base.frag"],
            "checks": ["DEBUG_KERNEL"],
            "check_notes": {"X": "a"},
            "build_column": "5.4-amd64",
            "make_vars": {"KCFLAGS": "-O2", "A": "b"},
            "stamp_headers": ["include/generated/autoconf.h"],
            "variants": {
                "gcov": {
                    "frags": ["gcov.frag"],
                    "checks": ["GCOV_KERNEL"],
                    "check_notes": {"Y": "b"},
                }
            },
        },
        "kgB-32": {
            "version": "1.2.3",
            "source": {"url": "https://x/b", "sha256": "0" * 64},
            "arch": "i386",
            "cc": "gcc",
            "patches": [],
            "frags": [],
            "checks": [],
            "check_notes": {},
            "variants": {"gcov": {"frags": ["gcov.frag"], "checks": []}},
        },
    },
    "images": {
        "kernel": "otto-kmodcov-kernel:2.6.32",
        "kernel_column": "2.6.32",
        "kernel_pins": "P",
    },
    "build_env": {"SOURCE_DATE_EPOCH": "1"},
}


def test_variants_expand_after_their_base_in_recipe_order():
    assert guest_ids(_SYNTH) == ["kgA-64", "kgA-64-gcov", "kgB-32", "kgB-32-gcov"]


def test_a_variant_adds_its_fragments_and_checks_and_never_touches_the_base():
    before = json.dumps(_SYNTH, sort_keys=True)
    v = kernel_entry(_SYNTH, "kgA-64-gcov")
    assert v["frags"] == ["base.frag", "gcov.frag"]
    assert v["checks"] == ["DEBUG_KERNEL", "GCOV_KERNEL"]
    assert v["check_notes"] == {"X": "a", "Y": "b"}
    assert v["variant"] == "gcov"
    assert "variants" not in v
    assert json.dumps(_SYNTH, sort_keys=True) == before
    assert kernel_entry(_SYNTH, "kgA-64") is _SYNTH["kernels"]["kgA-64"]


def test_the_word_size_of_a_32_bit_variant_is_32():
    assert word_of_entry(kernel_entry(_SYNTH, "kgB-32-gcov")) == "32"


def test_an_unknown_id_names_the_known_ones():
    with pytest.raises(KeyError, match="kgA-64-gcov"):
        kernel_entry(_SYNTH, "kgZ-64")


def test_a_new_entry_names_its_column_compiler_make_variables_and_stamped_headers():
    k = _SYNTH["kernels"]["kgA-64"]
    assert build_image_name(k, _SYNTH) == "otto-kmodcov-kernel:5.4-amd64"
    assert _make(k, _SYNTH).endswith(
        "HOSTCC=gcc 'HOSTCFLAGS_gen_init_cpio.o=-include /otto-shims/fixed_time.h"
        " -DOTTO_EPOCH=1' A=b KCFLAGS=-O2"
    )
    assert stamp_paths(k) == [".config", "include/generated/autoconf.h"]


@pytest.mark.parametrize("gid", _FIVE)
def test_a_2_6_entry_keeps_every_default(gid):
    r = load_recipe()
    k = kernel_entry(r, gid)
    assert (build_column(k, r), build_image_name(k, r), host_cc(k), make_vars(k)) == (
        "2.6.32",
        GOLDEN_BUILD_IMAGE["image"],
        "gcc-4.7",
        [],
    )
    assert stamp_paths(k) == GOLDEN_STAMPED
    text = source_record(gid, k, r, GOLDEN_BUILD_IMAGE)
    assert text == _record_text(gid, r)
    assert hashlib.sha256(text.encode()).hexdigest() == GOLDEN_RECORD_SHA[gid]


def test_an_unready_column_stops_the_whole_build_before_any_work(tmp_path, monkeypatch):
    calls = []
    for name in ("build_userland", "build_kernel", "fetch", "_docker", "image_record"):
        monkeypatch.setattr(builder, name, lambda *a, _n=name, **k: calls.append(_n))
    monkeypatch.setattr(
        builder,
        "column_unready",
        lambda c, script=None: None if c == "2.6.32" else f"{c}: not mirrored",
    )
    merged = {
        **load_recipe(),
        "kernels": {**load_recipe()["kernels"], "kgA-64": _SYNTH["kernels"]["kgA-64"]},
    }
    monkeypatch.setattr(builder, "load_recipe", lambda: merged)
    monkeypatch.setattr(builder, "GUEST_IDS", [*_FIVE, "kgA-64"])
    assert builder.main(["build", "kg2616-64", "kgA-64", "--out", str(tmp_path / "out")]) == 1
    assert calls == []


def test_column_unready_never_runs_the_scripts_main(tmp_path):
    stand_in = tmp_path / "p.sh"
    stand_in.write_text(
        '#!/usr/bin/env bash\ncolumn_ready() { echo "$1: no" >&2; return 1; }\n'
        f"main() {{ touch {tmp_path / 'ran'}; }}\n"
        'if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi\n'
    )
    assert column_unready("x", stand_in) == "x: no"
    assert not (tmp_path / "ran").exists()


def test_a_script_without_column_ready_treats_every_column_as_ready(tmp_path):
    stand_in = tmp_path / "p.sh"
    stand_in.write_text("#!/usr/bin/env bash\n")
    assert column_unready("2.6.32", stand_in) is None


def test_tree_rules_keep_what_the_default_drops_and_drop_nothing(tmp_path):
    _fake_tree(tmp_path)
    rules = TreeRules(keep_src=("arch/x86/kernel/e.c",), keep_o=("arch/x86/kernel/vmlinux.lds",))
    _trimmed_tree(tmp_path / "src", tmp_path / "o", "x86", tmp_path / "out", rules)
    got = _tree_listing(tmp_path / "out")
    extra = {"arch/x86/kernel/e.c", "arch/x86/kernel/vmlinux.lds"}
    assert [r for r in got if r[0] not in extra] == GOLDEN_TREE
    assert {r[0] for r in got} - {r[0] for r in GOLDEN_TREE} == extra


def test_no_rule_set_is_the_default_and_an_unknown_one_is_refused():
    r = load_recipe()
    assert tree_rules(r["kernels"]["kg2616-64"], r) == TreeRules()
    with pytest.raises(BuildError, match="kbuild-9"):
        tree_rules({"tree_rules": "kbuild-9"}, {"tree_rules": {"kbuild-3": {}}})


def test_a_named_rule_set_is_read_from_the_recipe():
    recipe = {"tree_rules": {"kbuild-3": {"keep_src": ["a/*"]}}}
    assert tree_rules({"tree_rules": "kbuild-3"}, recipe) == TreeRules(keep_src=("a/*",))


@pytest.mark.parametrize("gid", _FIVE)
def test_the_2_6_smoke_inputs_do_not_move(gid):
    k = load_recipe()["kernels"][gid]
    assert smoke_module_command(gid, k) == GOLDEN_SMOKE_MAKE[gid]
    assert kernel_cmdline(gid, k) == GOLDEN_CMDLINE[gid]
    assert machine_options(k) == list(MACHINE_OPTIONS)


def test_a_modern_entry_gets_its_memory_cmdline_and_make_variables():
    k = {
        "arch": "i386",
        "cc": "gcc",
        "hostcc": "gcc",
        "make_vars": {"A": "b"},
        "smoke": {"memory_mb": 512},
        "cmdline": ["debug_pagealloc=on"],
    }
    assert machine_options(k)[:2] == ["-m", "512"]
    assert kernel_cmdline("kgB-32-gcov", k).endswith("otto.host=kgB-32-gcov debug_pagealloc=on")
    assert smoke_module_command("kgB-32-gcov", k).endswith("HOSTCC=gcc A=b modules")


@pytest.mark.parametrize(
    ("kernel", "transcript", "release"),
    [
        ({}, "uname -r\n2.6.32.71\nINSMOD_RC=0\n", "2.6.32.71"),
        (
            {"smoke": {"release_regex": r"^(\d+\.\d+\.\d+)\s*$"}},
            "uname -r\n5.15.227\nINSMOD_RC=0\n",
            "5.15.227",
        ),
        ({}, "uname -r\n5.4.302\n", None),
    ],
)
def test_the_release_pattern_reads_the_entrys_uname(kernel, transcript, release):
    found = release_pattern(kernel).findall(transcript)
    assert (found[0] if found else None) == release


def test_logins_boots_the_expanded_32_bit_variant(tmp_path, monkeypatch):
    seen = []

    def fake_boot(gid, kernel, initrd, *a, **k):
        seen.append((gid, kernel["arch"], kernel.get("variant"), initrd))
        raise RuntimeError("stop")

    kg_b = {**_SYNTH["kernels"]["kgB-32"], "smoke": {"release_regex": r"^(1\.2\.3)$"}}
    recipe = {**_SYNTH, "kernels": {**_SYNTH["kernels"], "kgB-32": kg_b}}
    monkeypatch.setattr(builder, "_boot", fake_boot)
    monkeypatch.setattr(builder, "load_recipe", lambda: recipe)
    (tmp_path / "initramfs-32.cpio.gz").write_bytes(b"")
    with pytest.raises(RuntimeError, match="stop"):
        builder.logins("kgB-32-gcov", tmp_path, None, tmp_path / "bz", 1, 0)
    assert seen == [("kgB-32-gcov", "i386", "gcov", tmp_path / "initramfs-32.cpio.gz")]


@pytest.mark.parametrize(
    ("line", "marker"),
    [
        (
            "[   30.1] WARNING: CPU: 1 PID: 1 at kernel/locking/lockdep.c:4001 foo+0x1/0x2",
            "WARNING:",
        ),
        ("[   31.0] BUG: KASAN: slab-out-of-bounds in bar+0x1/0x2", "BUG:"),
        ("[   32.0] rcu: INFO: rcu_preempt detected stalls on CPUs/tasks:", "detected stalls"),
        ("[   32.0] INFO: rcu_sched self-detected stall on CPU", "detected stall"),
        ("[   33.0] watchdog: BUG: soft lockup - CPU#0 stuck for 22s!", "BUG:"),
        (
            "[   34.0] kmemleak: 2 new suspected memory leaks (see /sys/kernel/debug/kmemleak)",
            "suspected memory leak",
        ),
        ("[   34.5] kmemleak: Kernel memory leak detector disabled", "leak detector disabled"),
        (
            "[   35.0] INFO: task kworker/0:1:12 blocked for more than 120 seconds.",
            "INFO: task kworker/0:1:12 blocked for more than",
        ),
    ],
)
def test_the_shared_fault_list_sees_what_the_modern_kernels_print(line, marker):
    assert [m.group(0) for m in markers_pattern().finditer(line)] == [marker]
    assert console_findings(line) == [marker]


@pytest.mark.parametrize(
    "line",
    [
        "[    0.0] kasan: KernelAddressSanitizer initialized",
        "[    0.1] ODEBUG: selftest passed",
        "[    1.0] kmemleak: Kernel memory leak detector initialized (mem pool available: 15000)",
        "[    1.2] rcu: Preemptible hierarchical RCU implementation.",
    ],
)
def test_console_findings_ignore_modern_boot_banners(line):
    assert console_findings(line) == []


def test_a_ready_column_is_not_refused(tmp_path):
    stand_in = tmp_path / "p.sh"
    stand_in.write_text("#!/usr/bin/env bash\ncolumn_ready() { return 0; }\n")
    assert column_unready("x", stand_in) is None


def test_a_silent_refusal_still_names_the_column(tmp_path):
    stand_in = tmp_path / "p.sh"
    stand_in.write_text("#!/usr/bin/env bash\ncolumn_ready() { return 2; }\n")
    refusal = column_unready("x", stand_in)
    assert refusal is not None
    assert "x" in refusal
    assert "exit 2" in refusal


def test_a_command_failing_part_way_through_the_script_is_a_refusal(tmp_path):
    """errexit holds inside the sourced script, so a later ready column_ready does not hide it."""
    stand_in = tmp_path / "p.sh"
    stand_in.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\nfalse\ncolumn_ready() { return 0; }\n"
    )
    refusal = column_unready("x", stand_in)
    assert refusal is not None
    assert "could not source" in refusal


def test_a_missing_provisioning_script_is_a_refusal(tmp_path):
    refusal = column_unready("x", tmp_path / "absent.sh")
    assert refusal is not None
    assert "could not source" in refusal
    assert "absent.sh" in refusal


@pytest.mark.parametrize("tail", ["echo boom >&2; exit 3", "false", "exit 0"])
def test_a_script_failing_at_top_level_is_a_refusal(tmp_path, tail):
    stand_in = tmp_path / "p.sh"
    stand_in.write_text(f"#!/usr/bin/env bash\ncolumn_ready() {{ return 0; }}\n{tail}\n")
    refusal = column_unready("x", stand_in)
    assert refusal is not None
    assert "could not source" in refusal


@pytest.mark.parametrize(
    ("rules", "key"),
    [
        ({"keep_src": "arch/x86/*"}, "keep_src"),
        ({"keep_o": [1]}, "keep_o"),
        ("arch/x86/*", "kbuild-3"),
        ({"keep_sources": []}, "keep_sources"),
    ],
)
def test_malformed_rule_data_is_refused_naming_the_key(rules, key):
    with pytest.raises(BuildError, match=key):
        tree_rules({"tree_rules": "kbuild-3"}, {"tree_rules": {"kbuild-3": rules}})


def test_an_o_tree_file_a_rule_keeps_replaces_the_source_copy(tmp_path):
    """The O= tree wins a path both sides write, as it does without rules."""
    _fake_tree(tmp_path)
    rules = TreeRules(keep_src=("arch/x86/kernel/*",), keep_o=("Makefile", "kernel/*.o"))
    _trimmed_tree(tmp_path / "src", tmp_path / "o", "x86", tmp_path / "out", rules)
    assert (tmp_path / "out" / "Makefile").read_text() == "o:Makefile\n"
    assert (tmp_path / "out" / "kernel" / "h.o").read_text() == "o:kernel/h.o\n"
    assert (tmp_path / "out" / "arch/x86/kernel/e.c").read_text() == "src:arch/x86/kernel/e.c\n"


_MODERN = {
    **_SYNTH,
    "kernels": {
        "kgC-32": {
            "version": "5.15.227",
            "source": {"url": "https://x/c.tar.xz", "sha256": "0" * 64},
            "arch": "i386",
            "cc": "gcc",
            "hostcc": "gcc-11",
            "patches": [],
            "frags": [],
            "checks": [],
            "check_notes": {},
            "build_column": "5.15-amd64",
            "smoke": {"memory_mb": 512, "release_regex": r"^(\d+\.\d+\.\d+)\s*$"},
            "variants": {"gcov": {"frags": [], "checks": []}},
        },
        "kgD-64": {
            "version": "5.4.302",
            "source": {"url": "https://x/d.tar.xz", "sha256": "0" * 64},
            "arch": "x86_64",
            "cc": "gcc",
            "patches": [],
            "frags": [],
            "checks": [],
            "check_notes": {},
            "build_column": "5.4-amd64",
        },
    },
}


def test_smoke_of_a_32_bit_variant_uses_its_image_compiler_and_32_bit_initramfs(
    tmp_path, monkeypatch
):
    import tarfile

    out, work_root = tmp_path / "out", tmp_path / "work"
    out.mkdir()
    tree = tmp_path / "t" / "kgC-32-gcov-buildtree"
    tree.mkdir(parents=True)
    with tarfile.open(out / "kgC-32-gcov-buildtree.tar.xz", "w:xz") as tar:
        tar.add(tree, arcname="kgC-32-gcov-buildtree")
    (out / "initramfs-32.cpio.gz").write_bytes(b"INITRAMFS32")
    (out / "initramfs-64.cpio.gz").write_bytes(b"INITRAMFS64")
    docker, booted = [], []

    def fake_docker(image, mounts, cmd, log, env=None):
        docker.append((image, cmd))
        (next(iter(mounts)) / "mod" / "otto_smoke.ko").write_bytes(b"ko")
        return 0

    def fake_boot(gid, kernel, initrd, *a, **k):
        booted.append(initrd.read_bytes()[:11])
        raise RuntimeError("stop")

    monkeypatch.setattr(builder, "_docker", fake_docker)
    monkeypatch.setattr(builder, "_boot", fake_boot)
    with pytest.raises(RuntimeError, match="stop"):
        builder.smoke("kgC-32-gcov", _MODERN, out, work_root, None, tmp_path / "bz")
    assert docker == [
        (
            "otto-kmodcov-kernel:5.15-amd64",
            (
                "make -C /work/kgC-32-gcov-buildtree M=/work/mod ARCH=i386 CC=gcc HOSTCC=gcc-11"
                " modules"
            ),
        )
    ]
    assert booted == [b"INITRAMFS32"]


def _smoke_with_release(tmp_path, monkeypatch, gid, release):
    """Run smoke() end to end on fakes where telnet and ssh both report *release*."""
    import subprocess
    import tarfile

    from scripts.build_kmodcov_guest_images import _Guest

    out = tmp_path / "out"
    out.mkdir()
    tree = tmp_path / "t" / f"{gid}-buildtree"
    tree.mkdir(parents=True)
    with tarfile.open(out / f"{gid}-buildtree.tar.xz", "w:xz") as tar:
        tar.add(tree, arcname=f"{gid}-buildtree")
    for word in ("32", "64"):
        (out / f"initramfs-{word}.cpio.gz").write_bytes(b"")
    serial = tmp_path / "serial.log"
    serial.write_text("OTTO_GUEST_UP\n")
    proc = subprocess.Popen(["true"])
    proc.wait()

    def fake_docker(image, mounts, cmd, log, env=None):
        (next(iter(mounts)) / "mod" / "otto_smoke.ko").write_bytes(b"ko")
        return 0

    class FakeTelnet:
        def __init__(self, port):
            pass

        async def open(self, timeout):
            return None

        async def run(self, command, marker, timeout):
            return f"uname -r\n{release}\nINSMOD_RC=0\nRMMOD_RC=0\n"

        def send(self, text):
            return None

        def transcript(self):
            return ""

        async def close(self):
            return None

    async def fake_uname(port):
        return release

    results = []
    monkeypatch.setattr(builder, "_docker", fake_docker)
    monkeypatch.setattr(builder, "_boot", lambda *a, **k: _Guest(proc, 1, 2, serial))
    monkeypatch.setattr(
        builder,
        "_wait_for_login_prompt",
        lambda guest, result, started: result.update(telnet_ready_s=1.0) or True,
    )
    monkeypatch.setattr(builder, "OttoTelnet", FakeTelnet)
    monkeypatch.setattr(builder, "syslog_verdict", lambda transcript: "ok")
    monkeypatch.setattr(builder, "_ssh_uname", fake_uname)
    monkeypatch.setattr(builder, "_stop", lambda g: None)
    real_finish = builder._finish
    monkeypatch.setattr(
        builder,
        "_finish",
        lambda r, s, log, v: results.append(r) or real_finish(r, s, log, v),
    )
    builder.smoke(gid, load_recipe(), out, tmp_path / "work", None, tmp_path / "bz")
    return results[0]


def test_a_smoke_whose_two_channels_agree_on_another_milestone_fails(tmp_path, monkeypatch):
    result = _smoke_with_release(tmp_path, monkeypatch, "kg515-32-gcov", "6.17.13")
    assert result["release"] == result["ssh"] == "6.17.13"
    assert result["ok"] is False
    assert result["reason"] == "uname -r gave '6.17.13', but this guest is 5.15.227"


def test_a_smoke_whose_two_channels_report_the_entrys_version_passes(tmp_path, monkeypatch):
    result = _smoke_with_release(tmp_path, monkeypatch, "kg515-32-gcov", "5.15.227")
    assert (result["ok"], result["reason"]) == (True, "pass")


@pytest.mark.parametrize("gid", _FIVE)
def test_a_2_6_guests_own_release_is_its_entry_version(gid):
    """The 2.6 default pattern already reads the four-part release the entry pins."""
    k = load_recipe()["kernels"][gid]
    assert uname_release(k, f"uname -r\n{k['version']}\n") == k["version"]
    assert release_refusal(k, k["version"]) is None
    assert release_refusal(k, "2.6.99.1") is not None


def _run_logins_with_ssh_reply(tmp_path, monkeypatch, recipe, gid, reply):
    import subprocess

    from scripts.build_kmodcov_guest_images import _Guest

    async def fake_uname(port):
        return reply

    results = []
    proc = subprocess.Popen(["true"])
    proc.wait()
    monkeypatch.setattr(builder, "load_recipe", lambda: recipe)
    monkeypatch.setattr(
        builder, "_boot", lambda *a, **k: _Guest(proc, 1, 2, tmp_path / "serial.log")
    )
    monkeypatch.setattr(builder, "_wait_for_login_prompt", lambda *a: True)
    monkeypatch.setattr(builder, "_ssh_uname", fake_uname)
    monkeypatch.setattr(builder, "_stop", lambda g: None)
    monkeypatch.setattr(
        builder, "_finish", lambda r, s, log, v: results.append(r["ssh_ok"]) or True
    )
    builder.logins(gid, tmp_path, None, tmp_path / "bz", 0, 1)
    return results[0] == 1


@pytest.mark.parametrize(
    ("reply", "ok"),
    [
        ("5.15.227", True),
        ("Welcome to the guest\n5.15.227", True),
        ("2.6.32.71", False),
        ("5.15.227-rc1", False),
        ("6.17.13", False),
    ],
)
def test_logins_ssh_release_check_searches_with_the_entrys_pattern(
    tmp_path, monkeypatch, reply, ok
):
    assert _run_logins_with_ssh_reply(tmp_path, monkeypatch, _MODERN, "kgC-32", reply) is ok


def test_a_non_2_6_entry_without_a_release_regex_is_refused_before_any_work(
    tmp_path, monkeypatch, capsys
):
    calls = []
    for name in ("build_userland", "build_kernel", "fetch", "_docker", "image_record", "_boot"):
        monkeypatch.setattr(builder, name, lambda *a, _n=name, **k: calls.append(_n))
    monkeypatch.setattr(builder, "column_unready", lambda c, script=None: None)
    monkeypatch.setattr(builder, "load_recipe", lambda: _MODERN)
    monkeypatch.setattr(builder, "GUEST_IDS", guest_ids(_MODERN))
    out = str(tmp_path / "out")
    assert builder.main(["build", "kgD-64", "--out", out]) == 1
    assert builder.main(["smoke", "kgD-64", "--out", out]) == 1
    assert builder.main(["logins", "kgD-64", "--out", out]) == 1
    assert calls == []
    assert capsys.readouterr().err.count("smoke.release_regex") == 3


@pytest.mark.parametrize("gid", _FIVE)
def test_a_2_6_entry_needs_no_release_regex(gid):
    r = load_recipe()
    assert builder.entry_unready(gid, kernel_entry(r, gid), r) is None


# Dependency lines read at v3.13.11, v4.4.302, v5.4.302, v5.15.227, v6.17.13 (lib/Kconfig.debug,
# mm/Kconfig.debug, lib/Kconfig.kasan, kernel/rcu/Kconfig.debug, arch/x86/Kconfig).
_CORE = [
    "DEBUG_KERNEL",
    "DEBUG_FS",
    "SLUB_DEBUG",
    "SLUB_DEBUG_ON",
    "DEBUG_OBJECTS",
    "DEBUG_OBJECTS_FREE",
    "DEBUG_OBJECTS_TIMERS",
    "DEBUG_OBJECTS_WORK",
    "DEBUG_OBJECTS_RCU_HEAD",
    "DEBUG_OBJECTS_PERCPU_COUNTER",
    "DEBUG_KMEMLEAK",
    "DEBUG_VM",
    "DEBUG_VM_RB",
    "DEBUG_VIRTUAL",
    "DEBUG_MEMORY_INIT",
    "DEBUG_PER_CPU_MAPS",
    "DEBUG_SHIRQ",
    "DETECT_HUNG_TASK",
    "DEBUG_PREEMPT",
    "DEBUG_RT_MUTEXES",
    "DEBUG_SPINLOCK",
    "DEBUG_MUTEXES",
    "PROVE_LOCKING",
    "DEBUG_ATOMIC_SLEEP",
    "DEBUG_LIST",
    "DEBUG_SG",
    "DEBUG_NOTIFIERS",
    "DEBUG_PAGEALLOC",
]
DEBUG = {
    "3.13": [
        *_CORE,
        "DEBUG_STACKOVERFLOW",
        "DEBUG_CREDENTIALS",
        "LOCKUP_DETECTOR",
        "PROVE_RCU",
        "DEBUG_PI_LIST",
        "DEBUG_WRITECOUNT",
    ],
    "4.4": [
        *_CORE,
        "DEBUG_STACKOVERFLOW",
        "DEBUG_CREDENTIALS",
        "LOCKUP_DETECTOR",
        "DEBUG_PI_LIST",
        "SCHED_STACK_END_CHECK",
        "DEBUG_VM_VMACACHE",
        "RCU_EQS_DEBUG",
    ],
    "5.4": [
        *_CORE,
        "DEBUG_CREDENTIALS",
        "SOFTLOCKUP_DETECTOR",
        "SCHED_STACK_END_CHECK",
        "DEBUG_VM_VMACACHE",
        "DEBUG_VM_PGFLAGS",
        "DEBUG_PLIST",
        "WQ_WATCHDOG",
        "PAGE_POISONING",
        "RCU_EQS_DEBUG",
    ],
    "5.15": [
        *_CORE,
        "DEBUG_STACKOVERFLOW",
        "DEBUG_CREDENTIALS",
        "SOFTLOCKUP_DETECTOR",
        "SCHED_STACK_END_CHECK",
        "DEBUG_VM_VMACACHE",
        "DEBUG_VM_PGFLAGS",
        "DEBUG_VM_PGTABLE",
        "DEBUG_PLIST",
        "WQ_WATCHDOG",
        "PAGE_POISONING",
        "DEBUG_WX",
        "DEBUG_IRQFLAGS",
        "CSD_LOCK_WAIT_DEBUG",
        "RCU_EQS_DEBUG",
    ],
    "6.17": [
        *_CORE,
        "SOFTLOCKUP_DETECTOR",
        "SOFTLOCKUP_DETECTOR_INTR_STORM",
        "SCHED_STACK_END_CHECK",
        "DEBUG_VM_PGFLAGS",
        "DEBUG_VM_PGTABLE",
        "DEBUG_VM_MAPLE_TREE",
        "DEBUG_PLIST",
        "WQ_WATCHDOG",
        "PAGE_POISONING",
        "DEBUG_WX",
        "DEBUG_IRQFLAGS",
        "CSD_LOCK_WAIT_DEBUG",
        "DETECT_HUNG_TASK_BLOCKER",
        "PAGE_TABLE_CHECK",
        "SLUB_RCU_DEBUG",
        "RCU_EQS_DEBUG",
    ],
}
PREREQ = {  # fragment lines that are not checks
    "3.13": ["DEBUG_KMEMLEAK_EARLY_LOG_SIZE=4000"],
    # 4.4 keeps the leak detector's default early log (16000, lib/Kconfig.debug:520-524 at
    # v4.4.302); 3.13's default is 400, which boot overflows.
    "4.4": ["SPARSEMEM_MANUAL=y", "SPARSEMEM_VMEMMAP=y"],
    "5.4": ["DEBUG_PAGEALLOC_ENABLE_DEFAULT=y"],
    "5.15": ["DEBUG_PAGEALLOC_ENABLE_DEFAULT=y"],
    "6.17": [
        "DEBUG_PAGEALLOC_ENABLE_DEFAULT=y",
        "CSD_LOCK_WAIT_DEBUG_DEFAULT=y",
        "PAGE_TABLE_CHECK_ENFORCED=y",
        "IRQ_TIME_ACCOUNTING=y",
    ],
}
AUTO = {  # =y in the final config, set by another symbol; checks, in no fragment
    "3.13": [],
    "4.4": ["PROVE_RCU"],  # def_bool PROVE_LOCKING (lib/Kconfig.debug:1204)
    "5.4": [
        "LOCKUP_DETECTOR",
        "PROVE_RCU",
        "DEBUG_RWSEMS",
        "DEBUG_WW_MUTEX_SLOWPATH",
    ],  # selected / def_bool
    "5.15": ["LOCKUP_DETECTOR", "PROVE_RCU", "DEBUG_RWSEMS", "DEBUG_WW_MUTEX_SLOWPATH"],
    "6.17": [
        "LOCKUP_DETECTOR",
        "PROVE_RCU",
        "DEBUG_RWSEMS",
        "DEBUG_WW_MUTEX_SLOWPATH",
        "DEBUG_VM_IRQSOFF",
        "DEBUG_MAPLE_TREE",
    ],
}
# 4.4 offers x86_64 KASAN only with SPARSEMEM_VMEMMAP (arch/x86/Kconfig:82 at v4.4.302), so
# its sparse memory lines are 4.4 prerequisites; from 5.4 the arch offers KASAN unconditionally,
# and 6.17 cannot select SPARSEMEM_MANUAL on x86_64 (ARCH_SELECT_MEMORY_MODEL needs
# ARCH_FLATMEM_ENABLE).
KASAN_FRAG = ["KASAN"]
KASAN_ON = {
    "kg313-64": [],
    "kg44-64": ["KASAN"],
    "kg54-64": ["KASAN", "KASAN_GENERIC"],
    "kg515-64": ["KASAN", "KASAN_GENERIC"],
    "kg515-32": [],
    "kg617-64": ["KASAN", "KASAN_GENERIC"],
}
I386 = {
    "kg515-32": ["M686", "HIGHMEM4G", "DEBUG_HIGHMEM"]
}  # i386.frag, as the 2.6 i386 entries list them
ARCH_OFF = {
    "kg515-64": ["DEBUG_STACKOVERFLOW"],
    "kg515-32": ["CSD_LOCK_WAIT_DEBUG", "DEBUG_WX"],
}
AUTO_ARCH = {
    "kg515-32": ["DEBUG_KMAP_LOCAL"]
}  # selected by DEBUG_HIGHMEM in 5.15; appended to checks after I386

_SELFTEST = "a self-test or fault injector, not a check"
_INJECTOR = "on through fault-injection.frag; a fault injector, not a check"
_REPORT = "reports or counts, checks nothing"
NOTES = {  # check_notes keys per version; the reason group follows each key
    "3.13": {
        "DEBUG_KOBJECT": _REPORT,
        "DEBUG_KOBJECT_RELEASE": _SELFTEST,
        "DEBUG_OBJECTS_SELFTEST": _SELFTEST,
        "DEBUG_KMEMLEAK_TEST": _SELFTEST,
        "DEBUG_LOCKING_API_SELFTESTS": _SELFTEST,
        "DEBUG_WW_MUTEX_SLOWPATH": _SELFTEST,
        "PROVE_RCU_REPEATEDLY": _SELFTEST,
        "PROVE_RCU_DELAY": _SELFTEST,
        "FAIL_PAGE_ALLOC": _INJECTOR,
        "SLUB_STATS": _REPORT,
        "LOCK_STAT": _REPORT,
        "DEBUG_STACK_USAGE": _REPORT,
        "RCU_TRACE": _REPORT,
        "DEBUG_LOCKDEP": "debugs lockdep itself",
        "DEBUG_KMEMLEAK_DEFAULT_OFF": "kept off: it would leave the leak detector off at boot",
        "DEBUG_SLAB": "SLUB guest",
        "PAGE_POISONING": (
            "hidden; selected only where the arch lacks "
            "ARCH_SUPPORTS_DEBUG_PAGEALLOC, which x86 has"
        ),
        "HARDLOCKUP_DETECTOR": "needs a perf NMI that QEMU TCG does not provide",
        "SPARSE_RCU_POINTER": "a sparse annotation, not a runtime check",
        "KASAN": "not offered: x86_64 KASAN arrived in 4.0",
    },
    "4.4": {
        "DEBUG_KOBJECT": _REPORT,
        "DEBUG_KOBJECT_RELEASE": _SELFTEST,
        "DEBUG_OBJECTS_SELFTEST": _SELFTEST,
        "DEBUG_KMEMLEAK_TEST": _SELFTEST,
        "DEBUG_LOCKING_API_SELFTESTS": _SELFTEST,
        "DEBUG_WW_MUTEX_SLOWPATH": _SELFTEST,
        "PROVE_RCU_REPEATEDLY": _SELFTEST,
        "FAIL_PAGE_ALLOC": _INJECTOR,
        "SLUB_STATS": _REPORT,
        "LOCK_STAT": _REPORT,
        "DEBUG_STACK_USAGE": _REPORT,
        "PAGE_OWNER": _REPORT,
        "RCU_TRACE": _REPORT,
        "DEBUG_LOCKDEP": "debugs lockdep itself",
        "DEBUG_KMEMLEAK_DEFAULT_OFF": "kept off: it would leave the leak detector off at boot",
        "DEBUG_SLAB": "SLUB guest",
        "PAGE_POISONING": (
            "hidden in 4.4 (mm/Kconfig.debug:30-31, v4.4.302); selected only "
            "without ARCH_SUPPORTS_DEBUG_PAGEALLOC, which x86 has; absent from "
            "the hosted build's .config"
        ),
        "HARDLOCKUP_DETECTOR": "needs a perf NMI that QEMU TCG does not provide",
        "SPARSE_RCU_POINTER": "a sparse annotation, not a runtime check",
    },
    "5.4": {
        "DEBUG_KOBJECT": _REPORT,
        "DEBUG_KOBJECT_RELEASE": _SELFTEST,
        "DEBUG_OBJECTS_SELFTEST": _SELFTEST,
        "DEBUG_KMEMLEAK_TEST": _SELFTEST,
        "DEBUG_LOCKING_API_SELFTESTS": _SELFTEST,
        "DEBUG_RODATA_TEST": _SELFTEST,
        "TEST_DEBUG_VIRTUAL": _SELFTEST,
        "FAIL_PAGE_ALLOC": _INJECTOR,
        "SLUB_STATS": _REPORT,
        "LOCK_STAT": _REPORT,
        "DEBUG_STACK_USAGE": _REPORT,
        "PAGE_OWNER": _REPORT,
        "DEBUG_PAGE_REF": _REPORT,
        "DEBUG_LOCKDEP": "debugs lockdep itself",
        "DEBUG_KMEMLEAK_DEFAULT_OFF": "kept off: it would leave the leak detector off at boot",
        "PAGE_POISONING_NO_SANITY": "weakens the check",
        "PAGE_POISONING_ZERO": "weakens the check",
        "DEBUG_SLAB": "SLUB guest",
        "HARDLOCKUP_DETECTOR": "needs a perf NMI that QEMU TCG does not provide",
        "DEBUG_STACKOVERFLOW": (
            "x86_64 cannot select it: HAVE_DEBUG_STACKOVERFLOW is selected by "
            "X86_32 only (arch/x86/Kconfig:17)"
        ),
    },
    "5.15": {
        "DEBUG_KOBJECT": _REPORT,
        "DEBUG_KOBJECT_RELEASE": _SELFTEST,
        "DEBUG_OBJECTS_SELFTEST": _SELFTEST,
        "DEBUG_KMEMLEAK_TEST": _SELFTEST,
        "DEBUG_LOCKING_API_SELFTESTS": _SELFTEST,
        "DEBUG_RODATA_TEST": _SELFTEST,
        "TEST_DEBUG_VIRTUAL": _SELFTEST,
        "TEST_LOCKUP": _SELFTEST,
        "SLUB_KUNIT_TEST": _SELFTEST,
        "FAIL_PAGE_ALLOC": _INJECTOR,
        "SLUB_STATS": _REPORT,
        "LOCK_STAT": _REPORT,
        "DEBUG_STACK_USAGE": _REPORT,
        "PAGE_OWNER": _REPORT,
        "DEBUG_PAGE_REF": _REPORT,
        "PTDUMP_DEBUGFS": _REPORT,
        "DEBUG_LOCKDEP": "debugs lockdep itself",
        "DEBUG_KMEMLEAK_DEFAULT_OFF": "kept off: it would leave the leak detector off at boot",
        "DEBUG_SLAB": "SLUB guest",
        "HARDLOCKUP_DETECTOR": "needs a perf NMI that QEMU TCG does not provide",
        "PROVE_RAW_LOCK_NESTING": "PREEMPT_RT nesting rules a non-RT kernel does not follow",
    },
    "6.17": {
        "DEBUG_KOBJECT": _REPORT,
        "DEBUG_KOBJECT_RELEASE": _SELFTEST,
        "DEBUG_OBJECTS_SELFTEST": _SELFTEST,
        "DEBUG_LOCKING_API_SELFTESTS": _SELFTEST,
        "DEBUG_RODATA_TEST": _SELFTEST,
        "TEST_DEBUG_VIRTUAL": _SELFTEST,
        "TEST_LOCKUP": _SELFTEST,
        "SLUB_KUNIT_TEST": _SELFTEST,
        "FAIL_PAGE_ALLOC": _INJECTOR,
        "LOCK_STAT": _REPORT,
        "DEBUG_STACK_USAGE": _REPORT,
        "PAGE_OWNER": _REPORT,
        "DEBUG_PAGE_REF": _REPORT,
        "PTDUMP_DEBUGFS": _REPORT,
        "PER_VMA_LOCK_STATS": _REPORT,
        "DEBUG_LOCKDEP": "debugs lockdep itself",
        "DEBUG_KMEMLEAK_DEFAULT_OFF": "kept off: it would leave the leak detector off at boot",
        "HARDLOCKUP_DETECTOR": "needs a perf NMI that QEMU TCG does not provide",
        "PROVE_RAW_LOCK_NESTING": "PREEMPT_RT nesting rules a non-RT kernel does not follow",
        "DEBUG_VM_SHOOT_LAZIES": "needs MMU_LAZY_TLB_SHOOTDOWN, which x86 does not select",
        "DEBUG_CLOSURES": "bcache only, not built",
        "DEBUG_STACKOVERFLOW": (
            "x86_64 cannot select it: HAVE_DEBUG_STACKOVERFLOW is selected by "
            "X86_32 only (arch/x86/Kconfig:18)"
        ),
    },
}
_NO_NX_NOTE = (
    "no NX to check: X86_PAE depends on !HIGHMEM4G (arch/x86/Kconfig, v5.15.227) and this "
    "guest needs HIGHMEM4G, so no page is non-executable and the W^X warning cannot fire; "
    "the symbol stays in the shared fragment, and PAE is not chosen because DEBUG_VM_PGTABLE "
    "needs !X86_PAE"
)
ARCH_NOTES = {  # per id, beside NOTES[ver]
    "kg313-64": {"DEBUG_HIGHMEM": "no high memory on x86_64"},
    "kg44-64": {"DEBUG_HIGHMEM": "no high memory on x86_64"},
    "kg54-64": {"DEBUG_HIGHMEM": "no high memory on x86_64"},
    "kg515-64": {
        "DEBUG_HIGHMEM": "no high memory on x86_64",
        "DEBUG_STACKOVERFLOW": (
            "x86_64 cannot select it: HAVE_DEBUG_STACKOVERFLOW is selected by "
            "X86_32 only (arch/x86/Kconfig:18)"
        ),
    },
    "kg515-32": {
        "KASAN": "not offered on 32-bit x86",
        "CSD_LOCK_WAIT_DEBUG": "64BIT only (lib/Kconfig.debug, v5.15.227)",
        "DEBUG_WX": _NO_NX_NOTE,
    },
    "kg617-64": {"DEBUG_HIGHMEM": "no high memory on x86_64"},
}
VERSION = {
    "kg313-64": "3.13",
    "kg44-64": "4.4",
    "kg54-64": "5.4",
    "kg515-64": "5.15",
    "kg515-32": "5.15",
    "kg617-64": "6.17",
}


_MILESTONES = list(VERSION)
_COLUMN = {
    "kg313-64": "3.13-amd64",
    "kg44-64": "4.4-amd64",
    "kg54-64": "5.4-amd64",
    "kg515-64": "5.15-amd64",
    "kg515-32": "5.15-amd64",
    "kg617-64": "6.17-amd64",
}
_CMDLINE = {
    "kg313-64": [],
    "kg44-64": ["pci=noacpi", "debug_pagealloc=on"],
    "kg54-64": ["pci=noacpi", "page_poison=1"],
    "kg515-64": ["pci=noacpi", "page_poison=1", "csdlock_debug=1"],
    "kg515-32": ["pci=noacpi", "page_poison=1"],
    "kg617-64": ["pci=noacpi", "page_poison=1"],
}


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_only_the_3_13_guest_keeps_acpi_interrupt_routing(gid):
    """The PC machine of QEMU before 9.2 builds its PCI interrupt routing table in a 128-pass AML
    loop. Kernels from 4.16 on stop any AML loop after 30 seconds, and a slow checked kernel
    run without hardware virtualisation can pass that limit, so the network card gets no
    interrupt. An older kernel runs the loop to its end: the 4.4 guest, which has the address
    checker, takes minutes over it, and the 3.13 guest, which has not, does not.
    ``pci=noacpi`` routes from the firmware's MP table instead."""
    entry = kernel_entry(load_recipe(), gid)
    major, minor = (int(n) for n in entry["version"].split(".")[:2])
    words = entry.get("cmdline", [])
    if entry.get("variant") == "plain":
        # A plain kernel has no checks to slow it, and its command line is empty.
        assert words == []
        return
    skips_acpi = (major, minor) >= (4, 16) or "kasan.frag" in entry["frags"]
    assert ("pci=noacpi" in words) == skips_acpi
    if skips_acpi:
        assert words[0] == "pci=noacpi"
        assert "X86_MPPARSE" in entry["required"]


def _expected_checks(gid):
    ver = VERSION[gid]
    debug = [s for s in DEBUG[ver] if s not in ARCH_OFF.get(gid, [])]
    return [*debug, *AUTO[ver], *KASAN_ON[gid], *I386.get(gid, []), *AUTO_ARCH.get(gid, [])]


def test_the_guest_ids_are_the_five_then_the_milestones_each_with_gcov():
    assert [
        *(i for g in _FIVE for i in (g, f"{g}-plain")),
        *(i for m in _MILESTONES for i in (m, f"{m}-gcov", f"{m}-plain")),
    ] == GUEST_IDS
    assert list(load_recipe()["kernels"]) == [*_FIVE, *_MILESTONES]


@pytest.mark.parametrize("gid", _MILESTONES)
def test_a_milestone_checks_exactly_what_its_version_and_arch_can_select(gid):
    k = load_recipe()["kernels"][gid]
    assert k["checks"] == _expected_checks(gid)
    assert set(k["check_notes"]) == set(NOTES[VERSION[gid]]) | set(ARCH_NOTES[gid])
    assert not set(k["checks"]) & set(k["check_notes"])
    # The injector the fragment turns on: its note is the recipe's own words, not a group.
    injectors = {key for key, group in NOTES[VERSION[gid]].items() if group == _INJECTOR}
    assert {key: k["check_notes"][key] for key in injectors} == dict.fromkeys(injectors, _INJECTOR)


@pytest.mark.parametrize("gid", _MILESTONES)
def test_each_check_comes_from_its_named_fragment_or_from_none(gid):
    k = load_recipe()["kernels"][gid]
    ver = VERSION[gid]
    debug = dict(frag_lines([RECIPE_DIR / "config" / f"debug-{ver}.frag"]))
    # Values too: an activation symbol spelled "# CONFIG_X is not set" must not pass.
    assert debug == {f"CONFIG_{s}": "y" for s in DEBUG[ver]} | {
        f"CONFIG_{p.split('=')[0]}": p.split("=", 1)[1] for p in PREREQ[ver]
    } | {"CONFIG_MODVERSIONS": None, "CONFIG_EXPERT": "y"}
    kasan = {s for s, _ in frag_lines([RECIPE_DIR / "config" / "kasan.frag"])}
    assert kasan == {f"CONFIG_{s}" for s in KASAN_FRAG}
    in_frags = {s for s, _ in frag_lines(kernel_frags(k))}
    for auto in [*AUTO[ver], *AUTO_ARCH.get(gid, []), "KASAN_GENERIC"]:
        assert f"CONFIG_{auto}" not in in_frags, auto


_ACTIVATION = {  # the one symbol that switches a promised check on at boot
    "kg54-64": ["DEBUG_PAGEALLOC_ENABLE_DEFAULT"],
    "kg515-64": ["DEBUG_PAGEALLOC_ENABLE_DEFAULT"],
    "kg515-32": ["DEBUG_PAGEALLOC_ENABLE_DEFAULT"],
    "kg617-64": [
        "DEBUG_PAGEALLOC_ENABLE_DEFAULT",
        "CSD_LOCK_WAIT_DEBUG_DEFAULT",
        "PAGE_TABLE_CHECK_ENFORCED",
    ],
}


@pytest.mark.parametrize("gid", list(_ACTIVATION))
def test_a_final_config_without_an_activation_symbol_is_refused(gid):
    k = load_recipe()["kernels"][gid]
    frag = frag_lines(kernel_frags(k))
    wanted = {s: v for s, v in frag if v is not None}
    required = required_symbols(k)
    full = "".join(f"{s}={wanted.get(s, 'y')}\n" for s in sorted(required))
    assert required_lost(full, frag, required) == []
    for symbol in _ACTIVATION[gid]:
        name = f"CONFIG_{symbol}"
        assert name in required
        lost = full.replace(f"{name}=y\n", f"# {name} is not set\n")
        assert required_lost(lost, frag, required) == [name]


@pytest.mark.parametrize("gid", _MILESTONES)
def test_a_milestone_is_pinned_and_builds_in_its_own_amd64_column(gid):
    r = load_recipe()
    k = r["kernels"][gid]
    assert (
        k["source"]["url"]
        == f"https://cdn.kernel.org/pub/linux/kernel/v{k['version'][0]}.x/linux-{k['version']}.tar.xz"
    )
    assert re.fullmatch(r"[0-9a-f]{64}", k["source"]["sha256"])
    assert build_column(k, r) == _COLUMN[gid]
    assert (k["cc"], host_cc(k)) == ("gcc", "gcc")
    assert re.fullmatch(r"[0-9a-f]{64}", provision_recipe(_COLUMN[gid]))
    assert tree_rules(k, r) != TreeRules()
    assert k.get("cmdline", []) == _CMDLINE[gid]


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_no_symbol_is_spelled_twice_across_an_entrys_fragments(gid):
    symbols = [s for s, _ in frag_lines(kernel_frags(kernel_entry(load_recipe(), gid)))]
    assert len(symbols) == len(set(symbols)), sorted({s for s in symbols if symbols.count(s) > 1})


@pytest.mark.parametrize("gid", _MILESTONES)
def test_a_milestone_uses_slub_never_slab(gid):
    merged = dict(frag_lines(kernel_frags(load_recipe()["kernels"][gid])))
    assert merged["CONFIG_SLUB"] == "y"
    assert merged["CONFIG_SLAB"] is None
    assert "CONFIG_DEBUG_SLAB" not in merged
    assert "CONFIG_GCOV_KERNEL" not in merged


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_the_required_set_covers_every_check(gid):
    k = kernel_entry(load_recipe(), gid)
    assert {f"CONFIG_{c}" for c in k["checks"]} <= required_symbols(k)
    assert ("CONFIG_MULTIUSER" in required_symbols(k)) == (
        gid.split("-")[0] in {"kg44", "kg54", "kg515", "kg617"}
    )


@pytest.mark.parametrize("gid", _MILESTONES)
def test_the_gcov_variant_adds_only_the_kernels_gcov(gid):
    r = load_recipe()
    base, gcov = kernel_entry(r, gid), kernel_entry(r, f"{gid}-gcov")
    extra = dict(frag_lines(kernel_frags(gcov)))
    assert extra["CONFIG_GCOV_KERNEL"] == "y"
    assert extra["CONFIG_GCOV_PROFILE_ALL"] is None
    assert gcov["source"] is base["source"]
    assert gcov["checks"] == [*base["checks"], "GCOV_KERNEL"]


def test_the_32_bit_milestone_is_5_15_only():
    r = load_recipe()
    assert [g for g in _MILESTONES if r["kernels"][g]["arch"] == "i386"] == ["kg515-32"]
    assert word_of_entry(kernel_entry(r, "kg515-32-gcov")) == "32"


def test_6_17_carries_the_gcc_15_gcov_fix():
    major, minor, point = (
        int(x) for x in load_recipe()["kernels"]["kg617-64"]["version"].split(".")
    )
    assert (major, minor) == (6, 17)
    assert point >= 9


# Every per-guest value of the milestone entries, as literals: a wrong version, a mistyped
# hash or the 2.6 smoke memory on a modern guest fails here, not on a hosted build.
_CDN = "https://cdn.kernel.org/pub/linux/kernel"
_SMOKE = {"release_regex": "^(\\d+\\.\\d+\\.\\d+)\\s*$", "memory_mb": 512}
_STAMPS = ["include/generated/autoconf.h", "include/config/auto.conf"]
_NET_REQ = ["ETHERNET", "NET_VENDOR_INTEL", "UNIX98_PTYS"]
_FAULT_REQ = [
    "FAULT_INJECTION",
    "FAULT_INJECTION_DEBUG_FS",
    "FAILSLAB",
    "FAIL_PAGE_ALLOC",
    "MAGIC_SYSRQ",
]
_LITERAL = {
    "kg313-64": {
        "version": "3.13.11",
        "url": f"{_CDN}/v3.x/linux-3.13.11.tar.xz",
        "sha256": "fcd2fe4039246480f43ec4b8c965a9b04c316e4061a88b9fd867656b412d11da",
        "arch": "x86_64",
        "column": "3.13-amd64",
        "frags": ["base-modern.frag", "net-modern.frag", "debug-3.13.frag", "fault-injection.frag"],
        "required": [*_NET_REQ, *_FAULT_REQ],
        "cmdline": [],
    },
    "kg44-64": {
        "version": "4.4.302",
        "url": f"{_CDN}/v4.x/linux-4.4.302.tar.xz",
        "sha256": "35017bb40b604e0b577fc2b87e727632b46608a2ba3a4f5858b9177f58f376b3",
        "arch": "x86_64",
        "column": "4.4-amd64",
        "frags": [
            "base-modern.frag",
            "net-modern.frag",
            "debug-4.4.frag",
            "kasan.frag",
            "fault-injection.frag",
        ],
        "required": [*_NET_REQ, "MULTIUSER", "X86_MPPARSE", *_FAULT_REQ],
        "cmdline": ["pci=noacpi", "debug_pagealloc=on"],
    },
    "kg54-64": {
        "version": "5.4.302",
        "url": f"{_CDN}/v5.x/linux-5.4.302.tar.xz",
        "sha256": "ae6a3207f12aa4d6cfb0fa793ec9da4a6fcdfdcb57d869d63d6b77e3a8c1423d",
        "arch": "x86_64",
        "column": "5.4-amd64",
        "frags": [
            "base-modern.frag",
            "net-modern.frag",
            "debug-5.4.frag",
            "kasan.frag",
            "fault-injection.frag",
        ],
        "required": [
            *_NET_REQ,
            "MULTIUSER",
            "X86_MPPARSE",
            "DEBUG_PAGEALLOC_ENABLE_DEFAULT",
            *_FAULT_REQ,
        ],
        "cmdline": ["pci=noacpi", "page_poison=1"],
    },
    "kg515-64": {
        "version": "5.15.227",
        "url": f"{_CDN}/v5.x/linux-5.15.227.tar.xz",
        "sha256": "e866c524090e8d268eb49431f747ed561ef7fa27030073f40c4bf2e6bc9bd5fe",
        "arch": "x86_64",
        "column": "5.15-amd64",
        "frags": [
            "base-modern.frag",
            "net-modern.frag",
            "debug-5.15.frag",
            "kasan.frag",
            "fault-injection.frag",
        ],
        "required": [
            *_NET_REQ,
            "MULTIUSER",
            "X86_MPPARSE",
            "DEBUG_PAGEALLOC_ENABLE_DEFAULT",
            *_FAULT_REQ,
        ],
        "cmdline": ["pci=noacpi", "page_poison=1", "csdlock_debug=1"],
    },
    "kg515-32": {
        "version": "5.15.227",
        "url": f"{_CDN}/v5.x/linux-5.15.227.tar.xz",
        "sha256": "e866c524090e8d268eb49431f747ed561ef7fa27030073f40c4bf2e6bc9bd5fe",
        "arch": "i386",
        "column": "5.15-amd64",
        "frags": [
            "base-modern.frag",
            "net-modern.frag",
            "debug-5.15.frag",
            "i386.frag",
            "fault-injection.frag",
            "compat-32bit-time.frag",
        ],
        "required": [
            *_NET_REQ,
            "MULTIUSER",
            "X86_MPPARSE",
            "DEBUG_PAGEALLOC_ENABLE_DEFAULT",
            *_FAULT_REQ,
            "COMPAT_32BIT_TIME",
        ],
        "cmdline": ["pci=noacpi", "page_poison=1"],
    },
    "kg617-64": {
        "version": "6.17.13",
        "url": f"{_CDN}/v6.x/linux-6.17.13.tar.xz",
        "sha256": "116802dc3ad1646163cc6ffe9bddba24a8069b569135ec0523cd799064f2edb9",
        "arch": "x86_64",
        "column": "6.17-amd64",
        "frags": [
            "base-modern.frag",
            "net-modern.frag",
            "debug-6.17.frag",
            "kasan.frag",
            "fault-injection.frag",
        ],
        "required": [
            *_NET_REQ,
            "MULTIUSER",
            "X86_MPPARSE",
            "DEBUG_PAGEALLOC_ENABLE_DEFAULT",
            "CSD_LOCK_WAIT_DEBUG_DEFAULT",
            "PAGE_TABLE_CHECK_ENFORCED",
            *_FAULT_REQ,
        ],
        "cmdline": ["pci=noacpi", "page_poison=1"],
    },
}
_KBUILD_3 = {
    "keep_src": ["arch/x86/Makefile*", "arch/x86/include/uapi/*", "include/uapi/*"],
    "keep_o": [
        "arch/x86/include/generated/*",
        "include/generated/*",
        "include/config/*",
        "tools/objtool/objtool",
        "scripts/module*.lds",
        "scripts/mod/*",
        "Module.symvers",
    ],
}
_GCOV_NOTE = (
    'the kernel\'s own gcov, for coverage = "kernel"; otto_kmodcov is refused here (the kernel '
    "exports the same __gcov_* names), so this build is separate"
)


_PLAIN_NOTE = (
    "versioned symbols and no debugfs: the image that looks like a field kernel, MODVERSIONS on, "
    "DEBUG_KERNEL and DEBUG_FS off and no forced module loading"
)
_PLAIN_REQUIRED = {
    "kg2616-64": [],
    "kg2616-32": ["M686", "HIGHMEM4G"],
    "kg2625-64": [],
    "kg2625-32": ["M686", "HIGHMEM4G"],
    "kg2632-64": ["PM", "ACPI", "X86_PM_TIMER", "HPET_TIMER"],
    "kg313-64": _NET_REQ,
    "kg44-64": [*_NET_REQ, "MULTIUSER", "X86_MPPARSE"],
    "kg54-64": [*_NET_REQ, "MULTIUSER", "X86_MPPARSE"],
    "kg515-64": [*_NET_REQ, "MULTIUSER", "X86_MPPARSE"],
    "kg515-32": [*_NET_REQ, "MULTIUSER", "X86_MPPARSE", "M686", "HIGHMEM4G", "COMPAT_32BIT_TIME"],
    "kg617-64": [*_NET_REQ, "MULTIUSER", "X86_MPPARSE"],
}
_PLAIN_FRAGS = {
    "kg2616-64": ["base.frag", "net.frag", "plain.frag"],
    "kg2616-32": ["base.frag", "net.frag", "plain.frag", "i386.frag"],
    "kg2625-64": ["base.frag", "net.frag", "plain.frag"],
    "kg2625-32": ["base.frag", "net.frag", "plain.frag", "i386.frag"],
    "kg2632-64": ["base.frag", "net.frag", "plain.frag", "clock-2.6.32.frag"],
    "kg313-64": ["base-modern.frag", "net-modern.frag", "plain.frag", "plain-modern.frag"],
    "kg44-64": ["base-modern.frag", "net-modern.frag", "plain.frag", "plain-modern.frag"],
    "kg54-64": ["base-modern.frag", "net-modern.frag", "plain.frag", "plain-modern.frag"],
    "kg515-64": ["base-modern.frag", "net-modern.frag", "plain.frag", "plain-modern.frag"],
    "kg515-32": [
        "base-modern.frag",
        "net-modern.frag",
        "plain.frag",
        "i386.frag",
        "compat-32bit-time.frag",
        "plain-modern.frag",
    ],
    "kg617-64": ["base-modern.frag", "net-modern.frag", "plain.frag", "plain-modern.frag"],
}


def _plain_literal(gid: str) -> dict:
    return {
        "replace": True,
        "frags": _PLAIN_FRAGS[gid],
        "cmdline": [],
        "checks": ["MODVERSIONS"],
        "check_notes": {"MODVERSIONS": _PLAIN_NOTE},
        "required": _PLAIN_REQUIRED[gid],
    }


@pytest.mark.parametrize("gid", _FIVE)
def test_a_2_6_plain_variant_is_its_literal_expectation(gid):
    assert load_recipe()["kernels"][gid]["variants"] == {"plain": _plain_literal(gid)}


@pytest.mark.parametrize("gid", _MILESTONES)
def test_a_milestone_entry_is_its_literal_expectation(gid):
    want = _LITERAL[gid]
    k = load_recipe()["kernels"][gid]
    assert k["version"] == want["version"]
    assert k["source"] == {"url": want["url"], "sha256": want["sha256"]}
    assert k["arch"] == want["arch"]
    assert (k["cc"], k["hostcc"], k["build_column"]) == ("gcc", "gcc", want["column"])
    assert k["patches"] == []
    assert k["frags"] == want["frags"]
    assert k["required"] == want["required"]
    assert k.get("cmdline", []) == want["cmdline"]
    assert k["smoke"] == _SMOKE
    assert k["stamp_headers"] == _STAMPS
    assert k["tree_rules"] == "kbuild-3"
    assert k["variants"] == {
        "gcov": {
            "frags": ["gcov.frag"],
            "checks": ["GCOV_KERNEL"],
            "check_notes": {"GCOV_KERNEL": _GCOV_NOTE},
        },
        "plain": _plain_literal(gid),
    }
    assert machine_options(k)[machine_options(k).index("-m") + 1] == "512"


def test_the_kbuild_3_rule_set_is_its_literal_expectation():
    assert load_recipe()["tree_rules"] == {"kbuild-3": _KBUILD_3}


@pytest.mark.parametrize("gid", _MILESTONES)
def test_the_gcov_variant_is_its_base_plus_the_kernels_gcov_only(gid):
    r = load_recipe()
    base, gcov = kernel_entry(r, gid), kernel_entry(r, f"{gid}-gcov")
    assert gcov["frags"] == [*base["frags"], "gcov.frag"]
    assert gcov["checks"] == [*base["checks"], "GCOV_KERNEL"]
    assert gcov["check_notes"] == {**base["check_notes"], "GCOV_KERNEL": _GCOV_NOTE}
    assert required_symbols(gcov) == required_symbols(base) | {"CONFIG_GCOV_KERNEL"}
    for key in ("source", "version", "arch", "cc", "hostcc", "build_column", "smoke"):
        assert gcov[key] == base[key], key
    for key in ("cmdline", "required", "stamp_headers", "tree_rules", "patches"):
        assert gcov.get(key) == base.get(key), key
    assert set(gcov) == (set(base) - {"variants"}) | {"variant"}


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_a_debug_guest_from_2_6_25_and_no_other_requires_fault_injection(gid):
    """2.6.16 has no fault injection to turn on, and a plain image looks like a field kernel."""
    k = kernel_entry(load_recipe(), gid)
    injects = k.get("variant") != "plain" and not gid.startswith("kg2616-")
    assert ("fault-injection.frag" in k["frags"]) == injects
    assert [s for s in k.get("required", []) if s in _FAULT_REQ] == (_FAULT_REQ if injects else [])
    assert not set(_FAULT_REQ) & set(k["checks"])  # it injects failures and checks nothing


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_only_the_5_15_i386_guests_require_the_32_bit_time_calls(gid):
    k = kernel_entry(load_recipe(), gid)
    affected = gid in ("kg515-32", "kg515-32-gcov", "kg515-32-plain")
    assert ("compat-32bit-time.frag" in k["frags"]) == affected
    assert ("COMPAT_32BIT_TIME" in k.get("required", [])) == affected


@pytest.mark.parametrize("gid", _FIVE)
def test_every_check_a_2_6_debug_fragment_turns_on_is_required(gid):
    kernel = load_recipe()["kernels"][gid]
    turned_on = {
        s.removeprefix("CONFIG_")
        for s, v in frag_lines(
            [f for f in kernel_frags(kernel) if not f.name.startswith(("base", "net"))]
        )
        if v == "y"
    }
    assert turned_on <= {c.removeprefix("CONFIG_") for c in required_symbols(kernel)}, gid


def test_no_fragment_the_32_bit_milestone_lists_sets_a_64_bit_only_prerequisite():
    k = load_recipe()["kernels"]["kg515-32"]
    symbols = {s for s, _ in frag_lines(kernel_frags(k))}
    assert not symbols & {"CONFIG_KASAN", "CONFIG_SPARSEMEM_MANUAL", "CONFIG_SPARSEMEM_VMEMMAP"}


# The plain images: versioned symbols, no debugfs and no debug options, one per base.
_BASES = [*_FIVE, *_MILESTONES]
_PLAIN = [f"{g}-plain" for g in _BASES]
_I386_BASES = ["kg2616-32", "kg2625-32", "kg515-32"]
_RESOLVED_BEFORE = Path(__file__).parent / "data" / "kmodcov_debug_resolved_config.json"
_UNREBUILT = Path(__file__).parent / "data" / "kmodcov_unrebuilt_guests_config.json"
_TOY = {
    "kernels": {
        "kgT-64": {
            "version": "9.9.9",
            "source": {"url": "https://x/t", "sha256": "0" * 64},
            "arch": "x86_64",
            "cc": "gcc",
            "patches": ["p.patch"],
            "frags": ["base.frag", "debug.frag"],
            "cmdline": ["a=1"],
            "checks": ["DEBUG_KERNEL"],
            "check_notes": {"X": "x"},
            "required": ["R"],
            "smoke": {"memory_mb": 512},
            "variants": {
                "gcov": {"frags": ["gcov.frag"], "checks": ["GCOV_KERNEL"]},
                "plain": {
                    "replace": True,
                    "frags": ["base.frag", "plain.frag"],
                    "cmdline": [],
                    "checks": ["MODVERSIONS"],
                    "check_notes": {"MODVERSIONS": "m"},
                    "required": ["S"],
                },
            },
        }
    }
}


def test_a_replacing_variant_takes_its_own_lists():
    before = json.dumps(_TOY, sort_keys=True)
    v = kernel_entry(_TOY, "kgT-64-plain")
    assert v["frags"] == ["base.frag", "plain.frag"]
    assert v["cmdline"] == []
    assert v["checks"] == ["MODVERSIONS"]
    assert v["check_notes"] == {"MODVERSIONS": "m"}
    assert v["required"] == ["S"]
    assert v["variant"] == "plain"
    base = _TOY["kernels"]["kgT-64"]
    for key in ("version", "source", "arch", "cc", "patches", "smoke"):
        assert v[key] == base[key], key
    assert set(v) == (set(base) - {"variants"}) | {"variant"}
    assert json.dumps(_TOY, sort_keys=True) == before
    assert guest_ids(_TOY) == ["kgT-64", "kgT-64-gcov", "kgT-64-plain"]


def test_a_replacing_variant_without_a_list_has_it_empty():
    toy = json.loads(json.dumps(_TOY))
    toy["kernels"]["kgT-64"]["variants"]["plain"] = {"replace": True, "frags": ["plain.frag"]}
    v = kernel_entry(toy, "kgT-64-plain")
    assert (v["cmdline"], v["checks"], v["check_notes"], v["required"]) == ([], [], {}, [])


def _gcov_twin_recorded(base: dict) -> dict:
    """Today's merge of a gcov twin, written out independently of ``kernel_entry``."""
    merged = {k: v for k, v in base.items() if k != "variants"}
    extra = base["variants"]["gcov"]
    merged["frags"] = [*base["frags"], *extra["frags"]]
    merged["checks"] = [*base["checks"], *extra["checks"]]
    merged["check_notes"] = {**base["check_notes"], **extra["check_notes"]}
    merged["variant"] = "gcov"
    return merged


@pytest.mark.parametrize("gid", _MILESTONES)
def test_an_appending_variant_is_unchanged(gid):
    r = load_recipe()
    assert kernel_entry(r, f"{gid}-gcov") == _gcov_twin_recorded(r["kernels"][gid])


def test_every_base_has_a_plain_variant_after_its_others():
    r = load_recipe()
    assert [g for g in GUEST_IDS if g.endswith("-plain")] == _PLAIN
    for gid in _BASES:
        assert list(r["kernels"][gid]["variants"])[-1] == "plain", gid
        assert r["kernels"][gid]["variants"]["plain"]["replace"] is True, gid
    assert len(GUEST_IDS) == 28


@pytest.mark.parametrize("gid", _PLAIN)
def test_every_base_has_a_plain_variant_with_no_debug_fragment(gid):
    base = gid.removesuffix("-plain")
    k = kernel_entry(load_recipe(), gid)
    assert k["variant"] == "plain"
    assert "plain.frag" in k["frags"]
    assert not [f for f in k["frags"] if f.startswith("debug-")], k["frags"]
    assert "kasan.frag" not in k["frags"]
    assert "gcov.frag" not in k["frags"]
    assert k["cmdline"] == []
    assert ("clock-2.6.32.frag" in k["frags"]) == (base == "kg2632-64")
    assert ("i386.frag" in k["frags"]) == (base in _I386_BASES)
    assert k["checks"] == ["MODVERSIONS"]
    assert "field kernel" in k["check_notes"]["MODVERSIONS"]
    assert "allow_debug_kernel" not in k


def test_the_plain_fragment_is_its_literal_text():
    assert (RECIPE_DIR / "config" / "plain.frag").read_text() == (
        "CONFIG_MODVERSIONS=y\n"
        "# CONFIG_DEBUG_FS is not set\n"
        "# CONFIG_DEBUG_KERNEL is not set\n"
        "CONFIG_MAGIC_SYSRQ=y\n"
    )


@pytest.mark.parametrize("gid", _PLAIN)
def test_plain_effective_config_requires_modversions_and_forbids_debugfs(gid):
    k = kernel_entry(load_recipe(), gid)
    eff = effective_config(k)
    assert "CONFIG_MODVERSIONS" in eff.required
    assert not eff.required & {"CONFIG_DEBUG_FS", "CONFIG_DEBUG_KERNEL"}
    modern = {"CONFIG_EMBEDDED"} if not k["version"].startswith("2.6.") else set()
    assert eff.absent == {
        "CONFIG_DEBUG_FS",
        "CONFIG_MODULE_FORCE_LOAD",
        "CONFIG_DEBUG_KERNEL",
        "CONFIG_EXPERT",
        "CONFIG_DEBUG_HIGHMEM",
        *modern,
    }
    assert eff.frags == tuple(k["frags"])
    assert eff.cmdline == ()
    assert eff.checks == ("MODVERSIONS",)
    assert dict(eff.notes) == k["check_notes"]
    core = {
        "CONFIG_SMP",
        "CONFIG_PREEMPT",
        "CONFIG_E1000",
        "CONFIG_MODULE_UNLOAD",
        "CONFIG_PCI",
        "CONFIG_INET",
        "CONFIG_SERIAL_8250_CONSOLE",
        "CONFIG_BLK_DEV_INITRD",
        "CONFIG_MODVERSIONS",
    }
    own = {f"CONFIG_{c}" for c in [*k["checks"], *k.get("required", [])]}
    assert eff.required == core | own
    assert required_symbols(k) == core | own
    assert not {s for s in eff.required if "DEBUG" in s}, eff.required


def test_allowing_debug_kernel_drops_it_from_the_absent_set_only():
    toy = json.loads(json.dumps(_TOY))
    toy["kernels"]["kgT-64"]["variants"]["plain"]["allow_debug_kernel"] = True
    eff = effective_config(kernel_entry(toy, "kgT-64-plain"))
    assert eff.absent == {
        "CONFIG_DEBUG_FS",
        "CONFIG_MODULE_FORCE_LOAD",
        "CONFIG_EXPERT",
        "CONFIG_DEBUG_HIGHMEM",
        "CONFIG_EMBEDDED",
    }


_MODERN_PLAIN = [
    "kg313-64-plain",
    "kg44-64-plain",
    "kg54-64-plain",
    "kg515-64-plain",
    "kg515-32-plain",
    "kg617-64-plain",
]


@pytest.mark.parametrize("gid", _MODERN_PLAIN)
def test_a_modern_plain_image_lists_plain_modern_last(gid):
    assert kernel_entry(load_recipe(), gid)["frags"][-1] == "plain-modern.frag"


@pytest.mark.parametrize("gid", [g for g in GUEST_IDS if g not in _MODERN_PLAIN])
def test_no_other_image_lists_plain_modern(gid):
    assert "plain-modern.frag" not in kernel_entry(load_recipe(), gid)["frags"]


def test_the_plain_modern_fragment_sets_exactly_embedded_and_expert_off():
    lines = frag_lines([RECIPE_DIR / "config" / "plain-modern.frag"])
    assert lines == [("CONFIG_EMBEDDED", None), ("CONFIG_EXPERT", None)]


@pytest.mark.parametrize("gid", ["kg2616-64-plain", "kg2632-64-plain"])
def test_a_2_6_plain_image_may_keep_embedded(gid):
    eff = effective_config(kernel_entry(load_recipe(), gid))
    assert "CONFIG_EMBEDDED" not in eff.absent
    found = config_violations(_PLAIN_OK + "CONFIG_EMBEDDED=y\n", eff)
    assert "CONFIG_EMBEDDED is set" not in found


def test_a_modern_plain_config_with_embedded_is_a_violation():
    eff = effective_config(kernel_entry(load_recipe(), "kg54-64-plain"))
    found = config_violations(_PLAIN_OK + "CONFIG_EMBEDDED=y\n", eff)
    assert "CONFIG_EMBEDDED is set" in found


_NON_DEBUG = {
    "kg2616-32": {"CONFIG_M686", "CONFIG_HIGHMEM4G"},
    "kg2625-32": {"CONFIG_M686", "CONFIG_HIGHMEM4G"},
    "kg2632-64": {"CONFIG_PM", "CONFIG_ACPI", "CONFIG_X86_PM_TIMER", "CONFIG_HPET_TIMER"},
    "kg313-64": {"CONFIG_ETHERNET", "CONFIG_NET_VENDOR_INTEL", "CONFIG_UNIX98_PTYS"},
    "kg515-32": {
        "CONFIG_M686",
        "CONFIG_HIGHMEM4G",
        "CONFIG_MULTIUSER",
        "CONFIG_X86_MPPARSE",
        "CONFIG_COMPAT_32BIT_TIME",
    },
}


@pytest.mark.parametrize("gid", _BASES)
def test_plain_keeps_the_non_debug_prerequisites(gid):
    eff = effective_config(kernel_entry(load_recipe(), f"{gid}-plain"))
    always = {
        "CONFIG_SMP",
        "CONFIG_PREEMPT",
        "CONFIG_E1000",
        "CONFIG_PCI",
        "CONFIG_MODULE_UNLOAD",
        "CONFIG_INET",
        "CONFIG_SERIAL_8250_CONSOLE",
        "CONFIG_BLK_DEV_INITRD",
    }
    assert always | _NON_DEBUG.get(gid, set()) <= eff.required
    base = kernel_entry(load_recipe(), gid)
    debug_set = {
        s
        for s, _ in frag_lines(
            [
                f
                for f in kernel_frags(base)
                if f.name.startswith("debug-") or f.name in ("kasan.frag", "fault-injection.frag")
            ]
        )
    }
    kept = {f"CONFIG_{s}" for s in base.get("required", [])} - debug_set
    assert kept <= eff.required
    assert not (eff.required & debug_set) - {"CONFIG_MODVERSIONS"}


@pytest.mark.parametrize("gid", GUEST_IDS)
def test_a_debug_entry_has_todays_effective_config(gid):
    k = kernel_entry(load_recipe(), gid)
    if k.get("variant") == "plain":
        return
    eff = effective_config(k)
    assert eff.absent == frozenset()
    core = {
        "CONFIG_SMP",
        "CONFIG_PREEMPT",
        "CONFIG_DEBUG_KERNEL",
        "CONFIG_DEBUG_FS",
        "CONFIG_E1000",
        "CONFIG_MODULE_UNLOAD",
        "CONFIG_PCI",
        "CONFIG_INET",
        "CONFIG_SERIAL_8250_CONSOLE",
        "CONFIG_BLK_DEV_INITRD",
    }
    own = {f"CONFIG_{c}" for c in [*k["checks"], *k.get("required", [])]}
    assert eff.required == core | own
    assert required_symbols(k) == core | own
    assert eff.cmdline == tuple(k.get("cmdline", []))
    assert {"CONFIG_DEBUG_KERNEL", "CONFIG_DEBUG_FS"} <= eff.required


_PLAIN_OK = (
    "CONFIG_SMP=y\nCONFIG_PREEMPT=y\nCONFIG_E1000=y\nCONFIG_MODULE_UNLOAD=y\nCONFIG_PCI=y\n"
    "CONFIG_INET=y\nCONFIG_SERIAL_8250_CONSOLE=y\nCONFIG_BLK_DEV_INITRD=y\n"
    "CONFIG_MODVERSIONS=y\n# CONFIG_DEBUG_FS is not set\n# CONFIG_DEBUG_KERNEL is not set\n"
)


def _toy_plain():
    return effective_config(kernel_entry(_TOY, "kgT-64-plain"))


def test_a_plain_config_with_debug_fs_is_a_violation():
    text = _PLAIN_OK.replace("# CONFIG_DEBUG_FS is not set", "CONFIG_DEBUG_FS=y") + "CONFIG_S=y\n"
    assert config_violations(text, _toy_plain()) == ["CONFIG_DEBUG_FS is set"]


def test_a_plain_config_with_force_load_is_a_violation():
    text = _PLAIN_OK + "CONFIG_S=y\nCONFIG_MODULE_FORCE_LOAD=y\n"
    assert config_violations(text, _toy_plain()) == ["CONFIG_MODULE_FORCE_LOAD is set"]


def test_a_plain_config_without_modversions_is_a_violation():
    text = _PLAIN_OK.replace("CONFIG_MODVERSIONS=y", "# CONFIG_MODVERSIONS is not set")
    assert config_violations(text + "CONFIG_S=y\n", _toy_plain()) == [
        "CONFIG_MODVERSIONS is not set"
    ]


def test_a_symbol_the_kernel_does_not_know_counts_as_absent():
    # 2.6.16 has no MODULE_FORCE_LOAD at all: no line for it is not a violation.
    assert "MODULE_FORCE_LOAD" not in _PLAIN_OK
    assert config_violations(_PLAIN_OK + "CONFIG_S=y\n", _toy_plain()) == []


def test_a_module_valued_absent_symbol_is_a_violation():
    text = _PLAIN_OK + "CONFIG_S=y\nCONFIG_MODULE_FORCE_LOAD=m\n"
    assert config_violations(text, _toy_plain()) == ["CONFIG_MODULE_FORCE_LOAD is set"]


def test_a_config_refusal_names_the_image_and_what_broke():
    eff = _toy_plain()
    bad = _PLAIN_OK.replace("# CONFIG_DEBUG_FS is not set", "CONFIG_DEBUG_FS=y") + "CONFIG_S=y\n"
    assert config_violations(bad, eff)
    assert builder.config_refusal("kgT-64-plain", bad, eff) == (
        "kgT-64-plain: the configuration breaks its promise: ['CONFIG_DEBUG_FS is set']"
    )
    assert builder.config_refusal("kgT-64-plain", _PLAIN_OK + "CONFIG_S=y\n", eff) is None


@pytest.mark.parametrize("gid", _PLAIN)
def test_no_plain_fragment_list_turns_on_expert(gid):
    # EXPERT selects DEBUG_KERNEL on 3.13 and later, which a plain image refuses.
    resolved = dict(frag_lines(kernel_frags(kernel_entry(load_recipe(), gid))))
    assert resolved.get("CONFIG_EXPERT") is None, gid


@pytest.mark.parametrize("symbol", ["CONFIG_EXPERT", "CONFIG_DEBUG_HIGHMEM"])
def test_a_plain_config_with_expert_or_highmem_debugging_is_a_violation(symbol):
    text = _PLAIN_OK + f"CONFIG_S=y\n{symbol}=y\n"
    assert config_violations(text, _toy_plain()) == [f"{symbol} is set"]


_TOY_DEBUG_OK = (
    _PLAIN_OK.replace(
        "CONFIG_MODVERSIONS=y\n# CONFIG_DEBUG_FS is not set\n# CONFIG_DEBUG_KERNEL is not set\n",
        "CONFIG_DEBUG_FS=y\nCONFIG_DEBUG_KERNEL=y\n",
    )
    + "CONFIG_R=y\n"
)


def _drive_build_kernel(tmp_path, monkeypatch, gid, config, symvers):
    """Run ``_build_kernel`` on the toy recipe with every external step stubbed.

    The stubbed ``make allnoconfig`` writes *config*; ``make modules`` leaves a
    runnable genksyms and, when *symvers* is not ``None``, that ``Module.symvers``.
    Returns the docker commands run, or raises what the build raised. Reaching the
    build tree's archive is success.
    """
    import shutil
    import subprocess

    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    ran = []

    def fake_run(cmd, **kwargs):
        if cmd[0] == "tar":
            (work / "linux-9.9.9").mkdir()
        return subprocess.CompletedProcess(cmd, 0)

    def fake_docker(image, mounts, cmd, log, env=None):
        ran.append(cmd)
        o = work / "o"
        if cmd.endswith("allnoconfig"):
            (o / ".config").write_text(config)
        elif cmd.endswith("bzImage"):
            (o / "arch" / "x86" / "boot").mkdir(parents=True)
            (o / "arch" / "x86" / "boot" / "bzImage").write_bytes(b"bz")
        elif cmd.endswith("modules"):
            genksyms = o / "scripts" / "genksyms" / "genksyms"
            genksyms.parent.mkdir(parents=True)
            genksyms.write_text("elf\n")
            genksyms.chmod(0o755)
            if symvers is not None:
                (o / "Module.symvers").write_text(symvers)
        return 0

    def fake_tree(src, o, arch_dir, dest, rules=None):
        shutil.copytree(o, dest)

    class ArchivedError(Exception):
        pass

    def fake_tar(root, dest, arcname):
        if dest.name.endswith("-buildtree.tar.xz"):
            raise ArchivedError

    monkeypatch.setattr(builder, "build_image_name", lambda k, r: "img")
    monkeypatch.setattr(builder, "image_record", lambda i: {"image": i, "recipe_label": "l"})
    monkeypatch.setattr(builder, "provision_recipe", lambda c: "l")
    monkeypatch.setattr(builder, "build_column", lambda k, r: "c")
    monkeypatch.setattr(builder, "image_pin_mismatch", lambda *a: None)
    monkeypatch.setattr(builder, "tree_rules", lambda k, r: None)
    monkeypatch.setattr(builder, "fetch", lambda *a: tmp_path / "src.tar")
    monkeypatch.setattr(builder, "mirror_input", lambda *a: None)
    monkeypatch.setattr(builder, "build_env", lambda r: {})
    monkeypatch.setattr(builder, "_make", lambda k, r: "make")
    monkeypatch.setattr(builder, "kernel_frags", lambda k: [])
    monkeypatch.setattr(builder, "_arch_dir", lambda src, arch: "x86")
    monkeypatch.setattr(builder, "_trimmed_tree", fake_tree)
    monkeypatch.setattr(builder, "deterministic_tar_xz", fake_tar)
    monkeypatch.setattr(builder, "_docker", fake_docker)
    monkeypatch.setattr(builder.subprocess, "run", fake_run)
    toy = json.loads(json.dumps(_TOY))
    toy["kernels"]["kgT-64"]["patches"] = []
    toy["build_env"] = {"KBUILD_BUILD_TIMESTAMP": "t"}
    with pytest.raises(ArchivedError):
        builder._build_kernel(gid, toy, out, work, tmp_path, [], 1)
    return ran


def test_the_builder_archives_a_debug_tree_without_symbol_versions(tmp_path, monkeypatch):
    ran = _drive_build_kernel(tmp_path, monkeypatch, "kgT-64", _TOY_DEBUG_OK, None)
    assert ran[-1].endswith("modules")


def test_the_builder_archives_a_plain_tree_with_symbol_versions(tmp_path, monkeypatch):
    symvers = _SYMVERS_BY_ERA["2.6.32"]
    ran = _drive_build_kernel(
        tmp_path, monkeypatch, "kgT-64-plain", _PLAIN_OK + "CONFIG_S=y\n", symvers
    )
    assert ran[-1].endswith("modules")


def test_the_builder_refuses_a_plain_tree_without_symbol_versions(tmp_path, monkeypatch):
    with pytest.raises(builder.BuildError, match=r"Module\.symvers is missing"):
        _drive_build_kernel(tmp_path, monkeypatch, "kgT-64-plain", _PLAIN_OK + "CONFIG_S=y\n", None)


def test_the_builder_refuses_a_plain_config_before_building_the_kernel(tmp_path, monkeypatch):
    bad = _PLAIN_OK.replace("# CONFIG_DEBUG_FS is not set", "CONFIG_DEBUG_FS=y") + "CONFIG_S=y\n"
    with pytest.raises(builder.BuildError, match=r"breaks its promise.*CONFIG_DEBUG_FS is set"):
        _drive_build_kernel(tmp_path, monkeypatch, "kgT-64-plain", bad, None)


def test_moved_lines_leave_every_debug_id_resolved_the_same():
    """Each debug image's fragments resolve to the recorded final assignment per symbol, so a
    line moved between fragments changes no image."""
    recorded = json.loads(_RESOLVED_BEFORE.read_text())
    r = load_recipe()
    debug_ids = [g for g in GUEST_IDS if not g.endswith("-plain")]
    assert sorted(recorded) == sorted(debug_ids)
    assert len(debug_ids) == 17
    for gid in debug_ids:
        resolved = dict(frag_lines(kernel_frags(kernel_entry(r, gid))))
        assert resolved == recorded[gid], gid


def _unrebuilt_record() -> str:
    """The text ``_UNREBUILT`` must hold for the rebuild list and the recipe as they stand."""
    r = load_recipe()
    rebuilt = kmodcov_guests.rebuild_list()
    guests = {}
    for gid in GUEST_IDS:
        if gid not in rebuilt:
            k = kernel_entry(r, gid)
            guests[gid] = {"frags": list(k["frags"]), "required": sorted(required_symbols(k))}
    listed = {name for want in guests.values() for name in want["frags"]}
    fragments = {
        name: hashlib.sha256((RECIPE_DIR / "config" / name).read_bytes()).hexdigest()
        for name in sorted(listed)
    }
    return json.dumps({"fragments": fragments, "guests": guests}, indent=2) + "\n"


_REWRITE_UNREBUILT = (
    "uv run python -c 'import tests.unit.scripts.test_build_kmodcov_guest_images as t; "
    "t._UNREBUILT.write_text(t._unrebuilt_record())'"
)
"""Rewrites the record, from the checkout root. By hand only: a test that wrote it would
accept any change to a published guest."""


def test_no_guest_outside_the_rebuild_list_changes_its_configuration():
    """A published image cannot change, so neither may the fragments and required symbols the
    recipe gives it.

    For every guest the rebuild list leaves out, the fragment list, the content of each
    listed fragment and the required symbols are the recorded ones: editing a shared
    fragment in place is caught too, not only a changed list. A guest joins or leaves the
    record as it leaves or joins the rebuild list.
    """
    expected = _unrebuilt_record()
    # Compared outside the assert, so that a failure shows the message and not a long diff.
    same = _UNREBUILT.read_text() == expected
    assert same, (
        f"{_UNREBUILT} is not the configuration of the guests outside the rebuild list. If a "
        "guest not on the list changed, undo that or put the guest on the list: its published "
        "image cannot change. If the list itself changed, rewrite the record from the checkout "
        f"root with:\n\n{_REWRITE_UNREBUILT}\n\nwhich writes:\n{expected}"
    )


def test_the_plain_source_record_and_the_base_record_leave_the_plain_variant_out():
    r = load_recipe()
    for gid in _BASES:
        k = kernel_entry(r, gid)
        record = json.loads(source_record(gid, k, r, GOLDEN_BUILD_IMAGE))["kernel"]
        assert "plain" not in record.get("variants", {}), gid
        if gid in _FIVE:
            assert "variants" not in record, gid
        else:
            assert list(record["variants"]) == ["gcov"], gid
    plain = json.loads(
        source_record("kg2616-64-plain", kernel_entry(r, "kg2616-64-plain"), r, GOLDEN_BUILD_IMAGE)
    )["kernel"]
    assert plain["variant"] == "plain"


_SYMVERS_BY_ERA = {
    "2.6.16": "0xe41f3f10\tfirmware_unregister\tvmlinux\n0x6c007a75\tset_anon_super\tvmlinux\n",
    "2.6.25": "0x9ba0501e\tunregister_vt_notifier\tvmlinux\tEXPORT_SYMBOL_GPL\n",
    "2.6.32": "0x00000000\tper_cpu__softirq_work_list\tvmlinux\tEXPORT_SYMBOL\n"
    "0xbff4aeb9\tset_anon_super\tvmlinux\tEXPORT_SYMBOL\n",
    "modern": "0x1a2b3c4d\tset_anon_super\tvmlinux\tEXPORT_SYMBOL\tNS\n"
    "0x5e6f7a8b\tkmem_cache_alloc\tvmlinux\tEXPORT_SYMBOL\t\n",
}


def test_symvers_with_only_zero_crcs_is_a_problem():
    text = "0x00000000\ta\tvmlinux\tEXPORT_SYMBOL\n0x00000000\tb\tvmlinux\tEXPORT_SYMBOL\n"
    assert symvers_problems(text)


def test_one_zero_crc_among_real_ones_is_accepted():
    text = "0x00000000\ta\tvmlinux\tEXPORT_SYMBOL\n0xbff4aeb9\tb\tvmlinux\tEXPORT_SYMBOL\n"
    assert symvers_problems(text) == []


@pytest.mark.parametrize("text", ["", "\n\n"])
def test_an_empty_symvers_is_a_problem(text):
    assert symvers_problems(text)


@pytest.mark.parametrize(
    "line",
    [
        "garbage",
        "0x1234\tonly_two",
        "nothex\ta\tvmlinux",
        "0x\ta\tv",
        "0x1234 a vmlinux EXPORT_SYMBOL",
        "0x1234\ta\tvmlinux\tEXPORT_SYMBOL\tNS\textra",
    ],
)
def test_a_malformed_symvers_line_is_a_problem(line):
    assert symvers_problems(f"0xbff4aeb9\tb\tvmlinux\n{line}\n")


@pytest.mark.parametrize("era", sorted(_SYMVERS_BY_ERA))
def test_symvers_of_each_era_parses(era):
    assert symvers_problems(_SYMVERS_BY_ERA[era]) == []


@pytest.mark.parametrize("rules_name", [None, "kbuild-3"])
def test_a_plain_trimmed_tree_keeps_genksyms_and_symvers(tmp_path, rules_name):
    src, o = tmp_path / "src", tmp_path / "o"
    (src / "scripts" / "genksyms").mkdir(parents=True)
    (o / "scripts" / "genksyms").mkdir(parents=True)
    (src / "Makefile").write_text("m\n")
    (o / "scripts" / "genksyms" / "genksyms").write_text("elf\n")
    (o / "scripts" / "genksyms" / "genksyms").chmod(0o755)
    (o / "scripts" / "genksyms" / "genksyms.o").write_text("obj\n")
    (o / "Module.symvers").write_text(_SYMVERS_BY_ERA["2.6.32"])
    recipe = load_recipe()
    kernel = {"tree_rules": rules_name} if rules_name else {}
    _trimmed_tree(src, o, "x86", tmp_path / "out", tree_rules(kernel, recipe))
    assert (tmp_path / "out" / "Module.symvers").is_file()
    assert (tmp_path / "out" / "scripts" / "genksyms" / "genksyms").is_file()
    assert tree_refusal("g", tmp_path / "out") is None


def test_a_tree_without_genksyms_or_symvers_is_refused(tmp_path):
    (tmp_path / "scripts").mkdir()
    refusal = tree_refusal("g", tmp_path)
    assert refusal
    assert "Module.symvers" in refusal
    assert "genksyms" in refusal


@pytest.mark.parametrize(
    "text",
    ["0xBFF4AEB9\tb\tvmlinux\tEXPORT_SYMBOL\n", "0xbff4aeb9\tb\tvmlinux\tEXPORT_SYMBOL\r\n"],
)
def test_uppercase_hex_and_crlf_lines_are_accepted(text):
    assert symvers_problems(text) == []


def _tree_with(root: Path, symvers: str) -> Path:
    (root / "scripts" / "genksyms").mkdir(parents=True)
    (root / "scripts" / "genksyms" / "genksyms").write_text("elf\n")
    (root / "scripts" / "genksyms" / "genksyms").chmod(0o755)
    (root / "Module.symvers").write_text(symvers)
    return root


def test_a_well_formed_tree_is_accepted(tmp_path):
    assert tree_refusal("g", _tree_with(tmp_path, _SYMVERS_BY_ERA["2.6.32"])) is None


@pytest.mark.parametrize(
    ("mode", "body"), [(0o644, "elf\n"), (0o755, "")], ids=["not-executable", "empty"]
)
def test_a_genksyms_that_cannot_run_refuses_the_tree(tmp_path, mode, body):
    tree = _tree_with(tmp_path, _SYMVERS_BY_ERA["2.6.32"])
    genksyms = tree / "scripts" / "genksyms" / "genksyms"
    genksyms.write_text(body)
    genksyms.chmod(mode)
    refusal = tree_refusal("g", tree)
    assert refusal
    assert "genksyms" in refusal


@pytest.mark.parametrize(
    "line",
    [
        "0x100000000\ta\tvmlinux\tEXPORT_SYMBOL",
        "0x1234\t\tvmlinux\tEXPORT_SYMBOL",
        "0x1234\ta\t\tEXPORT_SYMBOL",
    ],
    ids=["wider-than-32-bits", "empty-symbol", "empty-module"],
)
def test_a_symvers_line_with_a_bad_field_is_a_problem(line):
    assert symvers_problems(f"0xbff4aeb9\tb\tvmlinux\n{line}\n")


def test_the_namespace_third_layout_is_accepted():
    assert symvers_problems("0x12345678\tprintk\t\tvmlinux\tEXPORT_SYMBOL\n") == []


@pytest.mark.parametrize(
    "line", ["0x12345678\tprintk\t\t\tEXPORT_SYMBOL", "0x12345678\t\tNS\tvmlinux\tEXPORT_SYMBOL"]
)
def test_a_five_field_line_without_a_module_or_symbol_is_a_problem(line):
    assert symvers_problems(f"0xbff4aeb9\tb\tvmlinux\n{line}\n")


def test_a_symbol_listed_twice_with_different_crcs_is_a_problem():
    text = "0xbff4aeb9\tb\tvmlinux\n0x12345678\tb\tvmlinux\n"
    problems = symvers_problems(text)
    assert problems
    assert "b" in problems[0]


def test_a_symbol_listed_twice_with_the_same_crc_is_accepted():
    assert symvers_problems("0xbff4aeb9\tb\tvmlinux\n0xbff4aeb9\tb\tvmlinux\n") == []


def test_an_all_zero_symvers_refuses_the_tree_naming_the_zero_crcs(tmp_path):
    tree = _tree_with(tmp_path, "0x00000000\ta\tvmlinux\tEXPORT_SYMBOL\n")
    refusal = tree_refusal("g", tree)
    assert refusal
    assert "zero" in refusal


def test_a_corrupt_symvers_lists_five_problems_and_a_count(tmp_path):
    tree = _tree_with(tmp_path, "junk\n" * 100)
    refusal = tree_refusal("g", tree)
    assert refusal
    assert refusal.count("not a symbol version") == 5
    assert "and 95 more" in refusal


def test_only_a_plain_effective_config_is_versioned():
    r = load_recipe()
    for gid in guest_ids(r):
        eff = effective_config(kernel_entry(r, gid))
        assert versioned(eff) is gid.endswith("-plain"), gid
    assert any(g.endswith("-gcov") for g in guest_ids(r))
