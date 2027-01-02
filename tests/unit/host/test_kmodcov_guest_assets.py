"""The published old-kernel guest images: pins, the fetch helper and the rebuild workflow.

The guests themselves are built by ``scripts/build_kmodcov_guest_images.py``;
these tests pin what a test run may fetch, from where, and that a published
release is never replaced in place.
"""

import errno
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

from scripts.build_kmodcov_guest_images import GUEST_IDS, guest_assets, load_recipe
from tests._fixtures import busybox, kmodcov_guests, kmodcov_published_all
from tests._fixtures.paths import CHECKOUT_ROOT

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

ROOT = CHECKOUT_ROOT
PINS = ROOT / "tests" / "_fixtures" / "kmodcov_guest_pins.json"
WORKFLOW = ROOT / ".github" / "workflows" / "kmodcov-guest-images.yml"
_FIVE_IDS = ("kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64")
_RELEASES = "https://github.com/ludachrish3/otto-sh/releases/download/"
RELEASE_BASE = f"{_RELEASES}ci-assets-kmodcov-guests-1/"
# The release each guest is pinned to now. A commit that pins a new release moves its guests here.
_PINNED_TO = {
    "ci-assets-kmodcov-guests-1": ("kg2616-64", "kg2616-32"),
    "ci-assets-kmodcov-guests-3": (
        "kg2616-64-plain",
        "kg2616-32-plain",
        "kg2625-64-plain",
        "kg2625-32-plain",
        "kg2632-64-plain",
        "kg313-64-plain",
        "kg44-64-plain",
        "kg54-64-plain",
        "kg515-64-plain",
        "kg617-64-plain",
    ),
    "ci-assets-kmodcov-guests-4": (
        "kg2625-64",
        "kg2625-32",
        "kg2632-64",
        "kg313-64",
        "kg313-64-gcov",
        "kg44-64",
        "kg44-64-gcov",
        "kg54-64",
        "kg54-64-gcov",
        "kg515-64",
        "kg515-64-gcov",
        "kg515-32",
        "kg515-32-gcov",
        "kg515-32-plain",
        "kg617-64",
        "kg617-64-gcov",
    ),
}


def _pins() -> dict:
    return json.loads(PINS.read_text())


def test_pins_cover_every_recipe_output():
    recipe = load_recipe()
    published = kmodcov_guests.GUESTS
    words = sorted({kmodcov_guests.word_of(gid, recipe) for gid in published})
    expected = {
        name
        for gid in published
        for name in (
            f"{gid}.bzImage",
            f"{gid}-buildtree.tar.xz",
            f"{gid}-config",
            f"{gid}-source.tar.xz",
        )
    }
    expected |= {f"initramfs-{w}.cpio.gz" for w in words}
    expected |= {f"userland-source-{w}.tar.xz" for w in words}
    assets = _pins()["assets"]
    assert set(assets) == expected
    assert all(re.fullmatch(r"[0-9a-f]{64}", sha) for sha in assets.values())
    assert set(kmodcov_guests.GUESTS) <= set(GUEST_IDS)


def test_the_published_guests_are_the_pinned_ids_in_recipe_order():
    pins = _pins()["assets"]
    assert tuple(g for g in GUEST_IDS if f"{g}.bzImage" in pins) == kmodcov_guests.GUESTS
    assert tuple(GUEST_IDS) == kmodcov_guests.GUESTS
    assert not kmodcov_guests.AWAITING_RELEASE
    # The five 2.6 guests lead, each followed by its plain build.
    bases = tuple(g for g in kmodcov_guests.GUESTS if not g.endswith("-plain"))
    assert bases[: len(_FIVE_IDS)] == _FIVE_IDS


def test_word_and_release_come_from_the_recipe():
    recipe = {
        "kernels": {
            "kgB-32": {
                "arch": "i386",
                "version": "5.15.9",
                "frags": [],
                "checks": [],
                "check_notes": {},
                "variants": {"gcov": {"frags": [], "checks": []}},
            }
        }
    }
    assert kmodcov_guests.word_of("kgB-32-gcov", recipe) == "32"
    assert kmodcov_guests.release_of("kgB-32-gcov", recipe) == "5.15.9"
    assert kmodcov_guests.release_of("kg2616-32") == "2.6.16.62"


def test_an_asset_of_another_release_is_fetched_from_that_release(monkeypatch):
    pins = {**_pins(), "asset_release": {"kg54-64.bzImage": "ci-assets-kmodcov-guests-2"}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    assert kmodcov_guests.url_for("kg54-64.bzImage").endswith(
        "/ci-assets-kmodcov-guests-2/kg54-64.bzImage"
    )
    assert kmodcov_guests.url_for("kg2616-64.bzImage").endswith(
        "/ci-assets-kmodcov-guests-1/kg2616-64.bzImage"
    )


def test_the_fetch_helper_runs_isolated_as_provisioning_runs_it():
    # Exactly how scripts/provision_kmodcov_kernels.sh calls it (`python3 -I <path> asset
    # <name>`), with a name refused before any download: the module imports alone, reads
    # the recipe and the pins, and answers.
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT / "tests/_fixtures/kmodcov_guests.py"),
            "asset",
            "no/such-asset",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 1
    assert "no/such-asset: " in done.stderr
    assert "is not a pinned kmodcov guest asset" in done.stderr


def _refuse_download(url: str, dest: Path) -> None:
    raise AssertionError(f"downloaded {url} under OTTO_KMODCOV_NO_PULL=1")


@pytest.mark.parametrize("cached", [None, b"corrupt"])
def test_a_mirror_only_fetch_refuses_a_missing_or_corrupt_cached_file(
    tmp_path, monkeypatch, cached
):
    body = b"pinned bytes"
    pins = {**_pins(), "assets": {"x.bin": hashlib.sha256(body).hexdigest()}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    monkeypatch.setattr(kmodcov_guests, "_download", _refuse_download)
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    if cached is not None:
        (tmp_path / "x.bin").write_bytes(cached)
    with pytest.raises(kmodcov_guests.AssetNotCachedError, match="OTTO_KMODCOV_NO_PULL=1 refuses"):
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    (tmp_path / "x.bin").write_bytes(body)
    assert kmodcov_guests.asset("x.bin", cache=tmp_path) == tmp_path / "x.bin"


def test_a_mirror_only_fetch_names_what_it_found_and_leaves_the_file_alone(tmp_path, monkeypatch):
    """The directory is one somebody else filled, and may be read-only: nothing in it is changed."""
    wanted, found = hashlib.sha256(b"pinned bytes").hexdigest(), hashlib.sha256(b"other")
    pins = {**_pins(), "assets": {"x.bin": wanted}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    monkeypatch.setattr(kmodcov_guests, "_download", _refuse_download)
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    (tmp_path / "x.bin").write_bytes(b"other")
    with pytest.raises(kmodcov_guests.AssetNotCachedError) as refused:
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    for said in ("x.bin", wanted, found.hexdigest(), str(tmp_path)):
        assert said in str(refused.value)
    assert (tmp_path / "x.bin").read_bytes() == b"other"


def test_the_cache_is_where_the_environment_names_it_else_the_users_own(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CACHE", raising=False)
    own = tmp_path / "home" / ".cache" / "otto" / "kmodcov-guests"
    assert kmodcov_guests.cache_dir() == own
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CACHE", "")
    assert kmodcov_guests.cache_dir() == own, "set and empty is not a directory"
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CACHE", str(tmp_path / "files"))
    assert kmodcov_guests.cache_dir() == tmp_path / "files"


def test_every_pin_is_listed_once_under_the_release_it_is_fetched_from():
    pins, releases = _pins(), kmodcov_guests.pinned_releases()
    assert set(releases) == {pins["inputs_release"], *_PINNED_TO}
    assert releases[pins["inputs_release"]] == pins["inputs"]
    listed = {
        name: release
        for release, files in releases.items()
        if release != pins["inputs_release"]
        for name in files
    }
    assert set(listed) == set(pins["assets"])
    for name, release in listed.items():
        assert releases[release][name] == pins["assets"][name]
        assert kmodcov_guests.url_for(name) == f"{_RELEASES}{release}/{name}"


def test_an_input_is_named_by_the_sha256_of_its_bytes():
    for name, pin in _pins()["inputs"].items():
        assert kmodcov_guests.input_named(pin) == name
    with pytest.raises(KeyError, match="0" * 64):
        kmodcov_guests.input_named("0" * 64)


def test_the_trees_of_a_kernel_are_those_of_every_variant_it_has(capsys):
    assert kmodcov_guests.main(["kernel-trees", "kg313-64"]) == 0
    assert capsys.readouterr().out.split() == [
        "3.13-x86_64",
        "3.13-x86_64-gcov",
        "3.13-x86_64-plain",
    ]
    assert kmodcov_guests.trees_of_kernel("kg2632-64") == ["2.6.32-guest", "2.6.32-x86_64-plain"]
    kernels = load_recipe()["kernels"]
    of_each = [tree for kernel in kernels for tree in kmodcov_guests.trees_of_kernel(kernel)]
    assert sorted(of_each) == sorted(kmodcov_guests.provisionable_trees())


@pytest.mark.parametrize("name", ["", "kg313-64-gcov", "busybox"])
def test_a_name_that_is_no_kernel_has_no_trees(name, capsys):
    assert kmodcov_guests.main(["kernel-trees", name]) == 1
    told = capsys.readouterr()
    assert told.out == ""
    assert "is not a kernel" in told.err


# --- an outside server that does not answer, and one that does ---------------------------------


class _Body(io.BytesIO):
    """An answer of a server: its bytes, and the length it said they have."""

    def __init__(self, sent: bytes, said: "int | None") -> None:
        super().__init__(sent)
        self.headers = {} if said is None else {"Content-Length": str(said)}


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid/x.bin", code, "no", {}, None)


class _Server:
    """What each request gets, in order (the last one for every later one), and the pauses."""

    def __init__(self, monkeypatch, *answers: object) -> None:
        self.answers = list(answers)
        self.asked = 0
        self.pauses: "list[float]" = []
        monkeypatch.setattr(urllib.request, "urlopen", self._open)
        monkeypatch.setattr(kmodcov_guests.time, "sleep", self.pauses.append)
        pins = {**_pins(), "assets": {"x.bin": hashlib.sha256(BODY).hexdigest()}}
        monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
        monkeypatch.delenv("OTTO_KMODCOV_NO_PULL", raising=False)

    def _open(self, url: str, timeout: float) -> _Body:
        answer = self.answers[min(self.asked, len(self.answers) - 1)]
        self.asked += 1
        if isinstance(answer, Exception):
            raise answer
        sent, said = answer
        return _Body(sent, said)


BODY = b"b" * 1000
PASSING = {
    "cut off": (BODY[:300], 1000),
    "timeout": TimeoutError("timed out"),
    "no route": urllib.error.URLError("no route to host"),
    "reset": ConnectionResetError("reset by peer"),
    "half a chunk": http.client.IncompleteRead(b"x"),
    "no status line": http.client.RemoteDisconnected("closed"),
    "busy": _http(503),
}


@pytest.mark.parametrize("trouble", PASSING.values(), ids=PASSING)
def test_a_download_the_network_broke_is_tried_again_after_a_growing_pause(
    tmp_path, monkeypatch, trouble
):
    server = _Server(monkeypatch, trouble, trouble, (BODY, 1000))
    assert kmodcov_guests.asset("x.bin", cache=tmp_path).read_bytes() == BODY
    assert server.asked == 3
    assert server.pauses == sorted(set(server.pauses)), "each pause is longer than the last"
    assert [path.name for path in tmp_path.iterdir()] == ["x.bin"]


@pytest.mark.parametrize("trouble", PASSING.values(), ids=PASSING)
def test_a_network_that_stays_broken_fails_after_a_few_tries_naming_the_file(
    tmp_path, monkeypatch, capsys, trouble
):
    server = _Server(monkeypatch, trouble)
    with pytest.raises(OSError, match=r"x\.bin.* after 3 tries") as failed:
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    assert not isinstance(failed.value, kmodcov_guests.AssetPinMismatch)
    assert server.asked == 3
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setenv(kmodcov_guests.CACHE_VARIABLE, str(tmp_path))
    assert kmodcov_guests.main(["asset", "x.bin"]) == 1
    assert "x.bin" in capsys.readouterr().err


def test_a_cut_off_download_says_how_much_of_the_file_came(tmp_path, monkeypatch):
    _Server(monkeypatch, (BODY[:300], 1000))
    with pytest.raises(OSError, match="300 of 1000 bytes"):
        kmodcov_guests.asset("x.bin", cache=tmp_path)


@pytest.mark.parametrize("code", [403, 404, 410, 429])
def test_a_refusal_is_an_answer_and_is_not_asked_for_again(tmp_path, monkeypatch, code):
    server = _Server(monkeypatch, _http(code))
    with pytest.raises(OSError, match=rf"x\.bin.*{code}"):
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    assert (server.asked, server.pauses) == (1, [])


@pytest.mark.parametrize("said", [1000, None])
def test_a_whole_file_that_is_another_one_is_not_asked_for_again(tmp_path, monkeypatch, said):
    server = _Server(monkeypatch, (b"c" * 1000, said))
    with pytest.raises(kmodcov_guests.AssetPinMismatch, match=r"x\.bin"):
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    assert (server.asked, server.pauses) == (1, [])


def test_a_full_disk_is_not_the_networks_and_is_not_tried_again(tmp_path, monkeypatch):
    server = _Server(monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    with pytest.raises(OSError, match="No space left"):
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    assert (server.asked, server.pauses) == (1, [])


def test_the_pauses_are_those_of_the_other_downloads_of_the_suite():
    """This file runs alone and can import nothing, so the numbers are held equal here."""
    assert kmodcov_guests.PAUSES_S == busybox._RETRY_BACKOFF_S


# --- what the tests read about a guest ----------------------------------------------------------


def test_a_guests_configuration_is_a_pinned_asset_that_test1_does_not_install():
    for gid in kmodcov_guests.GUESTS:
        name = kmodcov_guests.config_asset(gid)
        assert name in _pins()["assets"]
        assert name not in kmodcov_guests.installed_assets(gid)


def test_an_input_is_had_by_the_sha256_of_its_bytes(tmp_path, monkeypatch, capsys):
    pin = hashlib.sha256(b"deb").hexdigest()
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: {**_pins(), "inputs": {"x": pin}})
    monkeypatch.setenv(kmodcov_guests.CACHE_VARIABLE, str(tmp_path))
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    (tmp_path / "x").write_bytes(b"deb")
    assert kmodcov_guests.main(["input-of-sha256", pin]) == 0
    assert capsys.readouterr().out == f"{tmp_path / 'x'}\n"
    assert kmodcov_guests.main(["input-of-sha256", "0" * 64]) == 1
    assert "0" * 64 in capsys.readouterr().err
    (tmp_path / "x").write_bytes(b"other")
    assert kmodcov_guests.main(["input-of-sha256", pin]) == 1
    told = capsys.readouterr().err
    for said in ("x is not in", pin, hashlib.sha256(b"other").hexdigest()):
        assert said in told


def test_the_isolated_fetch_helper_refuses_to_download_when_mirror_only(tmp_path):
    # As provisioning runs it (`python3 -I`), with an empty cache under a scratch home: the
    # refusal comes before any download is tried.
    name = next(iter(_pins()["inputs"]))
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "tests/_fixtures/kmodcov_guests.py"), "input", name],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "OTTO_KMODCOV_NO_PULL": "1"},
    )
    assert done.returncode == 1
    assert f"{name}: {name} is not in " in done.stderr
    assert "OTTO_KMODCOV_NO_PULL=1 refuses any download" in done.stderr
    assert not any(tmp_path.rglob("*.part"))


def test_a_mismatched_asset_is_deleted_and_raises(tmp_path, monkeypatch):
    name = "kg2616-64-config"
    served: "list[str]" = []

    def fake_download(url: str, dest: Path) -> None:
        served.append(url)
        dest.write_bytes(b"not the pinned bytes")

    monkeypatch.setattr(kmodcov_guests, "_download", fake_download)
    with pytest.raises(kmodcov_guests.AssetPinMismatch, match=name):
        kmodcov_guests.asset(name, cache=tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert served == [RELEASE_BASE + name], "one attempt, from the release, no other host"


def test_a_cached_asset_is_verified_before_use(tmp_path, monkeypatch):
    body = b"pinned bytes"
    pins = {**_pins(), "assets": {"x.bin": hashlib.sha256(body).hexdigest()}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    (tmp_path / "x.bin").write_bytes(b"stale")
    calls: "list[str]" = []

    def serving(data: bytes):
        def fake_download(url: str, dest: Path) -> None:
            calls.append(url)
            dest.write_bytes(data)

        return fake_download

    monkeypatch.setattr(kmodcov_guests, "_download", serving(b"still wrong"))
    with pytest.raises(kmodcov_guests.AssetPinMismatch):
        kmodcov_guests.asset("x.bin", cache=tmp_path)
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "x.bin").write_bytes(b"stale again")
    monkeypatch.setattr(kmodcov_guests, "_download", serving(body))
    assert kmodcov_guests.asset("x.bin", cache=tmp_path) == tmp_path / "x.bin"
    assert (tmp_path / "x.bin").read_bytes() == body
    assert len(calls) == 2, "a stale cached copy is fetched again, never used"


def test_a_cached_file_that_vanishes_is_fetched(tmp_path, monkeypatch):
    body = b"pinned bytes"
    pins = {**_pins(), "assets": {"x.bin": hashlib.sha256(body).hexdigest()}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    real_sha256 = kmodcov_guests._sha256

    def racing_sha256(path: Path) -> str:
        if path == tmp_path / "x.bin" and not path.exists():
            raise FileNotFoundError(path)
        return real_sha256(path)

    def other_worker_unlinks(url: str, dest: Path) -> None:
        dest.write_bytes(body)

    (tmp_path / "x.bin").write_bytes(b"stale")
    original_unlink = Path.unlink

    def unlink_raced(self: Path, missing_ok: bool = False) -> None:
        # Another worker removed the stale file first: ours finds nothing.
        original_unlink(self, missing_ok=True)
        original_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(kmodcov_guests, "_sha256", racing_sha256)
    monkeypatch.setattr(kmodcov_guests, "_download", other_worker_unlinks)
    monkeypatch.setattr(Path, "unlink", unlink_raced)
    assert kmodcov_guests.asset("x.bin", cache=tmp_path) == tmp_path / "x.bin"
    monkeypatch.undo()
    assert (tmp_path / "x.bin").read_bytes() == body
    # And a file already gone before the check is not cached, not an error.
    (tmp_path / "x.bin").unlink()
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    monkeypatch.setattr(kmodcov_guests, "_download", other_worker_unlinks)
    assert kmodcov_guests.asset("x.bin", cache=tmp_path).read_bytes() == body


def test_a_matching_asset_is_kept_and_not_fetched_again(tmp_path, monkeypatch):
    body = b"pinned bytes"
    pins = {**_pins(), "assets": {"x.bin": hashlib.sha256(body).hexdigest()}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    calls: "list[str]" = []

    def fake_download(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(body)

    monkeypatch.setattr(kmodcov_guests, "_download", fake_download)
    first = kmodcov_guests.asset("x.bin", cache=tmp_path)
    second = kmodcov_guests.asset("x.bin", cache=tmp_path)
    assert first == second == tmp_path / "x.bin"
    assert first.read_bytes() == body
    assert len(calls) == 1


def test_an_unpinned_name_is_refused(tmp_path):
    with pytest.raises(KeyError, match="not-an-asset"):
        kmodcov_guests.asset("not-an-asset", cache=tmp_path)


def test_guest_names_its_three_files(tmp_path, monkeypatch):
    monkeypatch.setattr(kmodcov_guests, "asset", lambda name, cache=None: tmp_path / name)
    images = kmodcov_guests.guest("kg2625-32")
    assert images.bzimage == tmp_path / "kg2625-32.bzImage"
    assert images.initramfs == tmp_path / "initramfs-32.cpio.gz"
    assert images.buildtree == tmp_path / "kg2625-32-buildtree.tar.xz"
    with pytest.raises(KeyError):
        kmodcov_guests.guest("kg9999-64")


def test_fetch_url_is_the_release_only():
    pins = _pins()
    assert pins["release"] == "ci-assets-kmodcov-guests-1"
    assert pins["inputs_release"] == "ci-assets-kmodcov-inputs-2"
    release_of = {
        name: release
        for release, gids in _PINNED_TO.items()
        for name in guest_assets(list(gids), load_recipe(), with_userland=False)
    }
    # The shared userland is never rebuilt: it stays in release 1.
    shared = {n for n in pins["assets"] if n.startswith(("initramfs-", "userland-source-"))}
    assert set(pins["assets"]) == {*release_of, *shared}
    for name in pins["assets"]:
        release = release_of.get(name, "ci-assets-kmodcov-guests-1")
        assert kmodcov_guests.url_for(name) == f"{_RELEASES}{release}/{name}"
    assert pins["asset_release"] == {n: r for n, r in release_of.items() if r != pins["release"]}


def test_the_state_before_the_later_releases_does_not_follow_the_live_pins(monkeypatch):
    moved = _pins()
    moved["asset_release"]["kg2625-64.bzImage"] = "ci-assets-kmodcov-guests-4"
    moved["assets"]["kg2625-64.bzImage"] = "f" * 64
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: moved)
    past = kmodcov_published_all.five_published_pins()
    assert past["assets"] == kmodcov_published_all.RELEASE_1_ASSETS
    assert past["assets"]["kg2625-64.bzImage"] != "f" * 64
    assert past["release"] == "ci-assets-kmodcov-guests-1"
    assert "asset_release" not in past
    assert "rebuild" not in past
    recipe = load_recipe()
    assert set(past["assets"]) == set(guest_assets(list(_FIVE_IDS), recipe, with_userland=True))


# The rebuild list: the published guests the next release builds again.

_R1, _R2, _R3 = (f"ci-assets-kmodcov-guests-{n}" for n in (1, 2, 3))
_LIST_RECIPE = {
    "kernels": {
        "kgA-64": {"variants": {"gcov": {}, "kasan": {}, "plain": {"replace": True}}},
        "kgB-32": {},
    }
}
_FAMILY = ("kgA-64", "kgA-64-gcov", "kgA-64-kasan")


def _list_pins(rebuild: "dict[str, str]", **moved: str) -> dict:
    """Pins of every guest of ``_LIST_RECIPE``: release 1, or 2 for the kgA-64 family."""
    names = {
        f"{gid}{suffix}": _R2 if gid.startswith("kgA") else _R1
        for gid in kmodcov_guests.guest_ids(_LIST_RECIPE)
        for suffix in kmodcov_guests.ASSET_SUFFIXES
    }
    names.update(moved)
    return {
        "release": _R1,
        "assets": dict.fromkeys(names, "0" * 64),
        "asset_release": {n: r for n, r in names.items() if r != _R1},
        "rebuild": rebuild,
    }


def test_the_committed_rebuild_list_and_pins_are_sound():
    pins = _pins()
    assert kmodcov_guests.rebuild_list() == pins["rebuild"]
    assert kmodcov_guests.rebuild_violations(pins, load_recipe()) == []


def test_pins_without_a_rebuild_list_ask_for_no_rebuild(monkeypatch):
    pins = _list_pins({})
    del pins["rebuild"]
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    assert kmodcov_guests.rebuild_list() == {}
    assert kmodcov_guests.rebuild_violations(pins, _LIST_RECIPE) == []


@pytest.mark.parametrize(
    "rebuild",
    [
        {},
        dict.fromkeys(_FAMILY, _R2),
        # A plain build replaces its base's fragments: neither needs the other.
        dict.fromkeys([*_FAMILY, "kgA-64-plain"], _R2),
        {"kgA-64-plain": _R2},
        {"kgB-32": _R1},
    ],
    ids=["empty", "base-and-twins", "with-plain", "plain-alone", "in-the-default-release"],
)
def test_a_sound_rebuild_list_has_no_violation(rebuild):
    assert kmodcov_guests.rebuild_violations(_list_pins(rebuild), _LIST_RECIPE) == []


def test_a_listed_id_that_is_not_in_the_recipe_is_refused():
    assert kmodcov_guests.rebuild_violations(_list_pins({"kgZ-64": _R1}), _LIST_RECIPE) == [
        "kgZ-64 is on the rebuild list but is not a guest of the build recipe"
    ]


def test_a_listed_guest_with_no_pins_is_refused():
    pins = _list_pins({"kgB-32": _R1})
    for name in guest_assets(["kgB-32"], _LIST_RECIPE, with_userland=False):
        del pins["assets"][name]
    assert kmodcov_guests.rebuild_violations(pins, _LIST_RECIPE) == [
        "kgB-32 is on the rebuild list but has no pins: a guest never published is built unlisted"
    ]


def test_a_listed_base_without_a_twin_is_refused_naming_each():
    assert kmodcov_guests.rebuild_violations(_list_pins({"kgA-64": _R2}), _LIST_RECIPE) == [
        "kgA-64 is on the rebuild list without its twin kgA-64-gcov: they are rebuilt together",
        "kgA-64 is on the rebuild list without its twin kgA-64-kasan: they are rebuilt together",
    ]


def test_a_listed_twin_without_its_base_is_refused():
    assert kmodcov_guests.rebuild_violations(_list_pins({"kgA-64-gcov": _R2}), _LIST_RECIPE) == [
        "kgA-64-gcov is on the rebuild list without its base kgA-64: they are rebuilt together"
    ]


def test_a_listed_guest_pinned_to_another_release_than_recorded_is_refused():
    assert kmodcov_guests.rebuild_violations(_list_pins({"kgA-64-plain": _R1}), _LIST_RECIPE) == [
        (
            f"kgA-64-plain is on the rebuild list as pinned to {_R1} but is pinned to {_R2}: "
            "the commit that pinned its result did not empty the list, "
            "or the recorded release is wrong"
        )
    ]


@pytest.mark.parametrize("suffix", kmodcov_guests.ASSET_SUFFIXES)
def test_a_guest_whose_assets_name_two_releases_is_refused_listed_or_not(suffix):
    moved = {f"kgB-32{suffix}": _R3}
    mixed = f"the four assets of kgB-32 do not name one release: they name {_R1} and {_R3}"
    assert kmodcov_guests.rebuild_violations(_list_pins({}, **moved), _LIST_RECIPE) == [mixed]
    assert kmodcov_guests.rebuild_violations(
        _list_pins({"kgB-32": _R1}, **moved), _LIST_RECIPE
    ) == [
        mixed,
        (
            f"kgB-32 is on the rebuild list as pinned to {_R1} but is pinned to {_R1} and {_R3}: "
            "the commit that pinned its result did not empty the list, "
            "or the recorded release is wrong"
        ),
    ]


@pytest.mark.parametrize("suffix", kmodcov_guests.ASSET_SUFFIXES)
def test_a_guest_with_only_some_of_its_assets_pinned_is_refused(suffix):
    pins = _list_pins({})
    del pins["assets"][f"kgB-32{suffix}"]
    assert kmodcov_guests.rebuild_violations(pins, _LIST_RECIPE) == [
        f"the four assets of kgB-32 do not name one release: kgB-32{suffix} has no pin"
    ]


def _steps() -> "list[dict]":
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["steps"]


def _step(name: str) -> dict:
    (step,) = [s for s in _steps() if s.get("name") == name]
    return step


def test_no_workflow_answers_for_the_provisioning_scripts_check_of_an_emulator():
    """The script knows that an x86_64 runner runs amd64 itself: a bypass would also hide the day
    a job runs on another machine."""
    for path in WORKFLOW.parent.glob("*.yml"):
        assert "OTTO_KMODCOV_BINFMT_CHECK" not in path.read_text(), path.name
    build = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]
    assert build["runs-on"] == "ubuntu-24.04"


def test_assets_are_never_replaced_in_place():
    pins = _pins()
    assert re.fullmatch(r"ci-assets-kmodcov-guests-[1-9][0-9]*", pins["release"])
    assert re.fullmatch(r"ci-assets-kmodcov-inputs-[1-9][0-9]*", pins["inputs_release"])
    steps = _steps()
    names = [s.get("name") for s in steps]
    call = 'scripts/check_kmodcov_guests_release_number.sh "$RELEASE"'
    assert call in _step("Refuse a release number already used")["run"]
    upload = _step("Upload as a draft release (the owner publishes it)")["run"]
    assert names.index("Refuse a release number already used") < names.index(
        "Upload as a draft release (the owner publishes it)"
    )
    assert upload.index(call) < upload.index("gh release create")
    create = upload[upload.index("gh release create") :]
    assert "--draft" in create.split("\n", 1)[0]
    text = WORKFLOW.read_text()
    for forbidden in ("gh release edit", "gh release delete", "--clobber", "|| true"):
        assert forbidden not in text


def test_dispatch_inputs_never_reach_a_script_unvalidated():
    for step in _steps():
        assert "${{" not in step.get("run", ""), step.get("name")
    env = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["env"]
    assert env["RELEASE_NUMBER"] == "${{ inputs.release_number }}"
    assert env["INPUTS_RELEASE_NUMBER"] == "${{ inputs.inputs_release_number }}"
    first = next(s for s in _steps() if "run" in s)
    assert first["name"] == "Validate the dispatch inputs"
    assert '[[ "$RELEASE_NUMBER" =~ ^[1-9][0-9]{0,5}$ ]]' in first["run"]
    assert '[ -z "$RELEASE_NUMBER" ]' in first["run"]
    assert env["ONLY"] == "${{ inputs.only }}"
    inputs = yaml.safe_load(WORKFLOW.read_text())[True]["workflow_dispatch"]["inputs"]
    assert inputs["release_number"]["required"] is False
    assert inputs["only"] == {
        "description": "space-separated guest ids to build and smoke as a probe: "
        "no release is created or touched",
        "required": False,
        "default": "",
    }
    assert '[[ "$INPUTS_RELEASE_NUMBER" =~ ^[1-9][0-9]*$ ]]' in first["run"]


def test_the_dispatch_default_is_the_pinned_inputs_release():
    inputs = yaml.safe_load(WORKFLOW.read_text())[True]["workflow_dispatch"]["inputs"]
    pinned = _pins()["inputs_release"]
    assert f"ci-assets-kmodcov-inputs-{inputs['inputs_release_number']['default']}" == pinned


def test_inputs_are_checked_against_the_committed_pins():
    inputs = _pins()["inputs"]
    assert {"SHA256SUMS", "MANIFEST.tsv", "linux-2.6.16.62.tar.gz"} <= set(inputs)
    assert all(re.fullmatch(r"[0-9a-f]{64}", sha) for sha in inputs.values())
    assert len(set(inputs.values())) == len(inputs), "each input is found by its sha256"
    run = _step("Fetch and verify the inputs against the committed pins")["run"]
    assert 'python3 scripts/verify_kmodcov_inputs.py "$PINS"' in run
    assert "sha256sum -c" not in WORKFLOW.read_text()
    assert yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["env"]["PINS"] == str(
        PINS.relative_to(ROOT)
    )


def test_actions_are_pinned_like_the_other_workflows():
    uses = [s["uses"] for s in _steps() if "uses" in s]
    assert [u.split("@")[0] for u in uses] == [
        "actions/checkout",
        "astral-sh/setup-uv",
        "actions/upload-artifact",
        "actions/upload-artifact",
    ]
    others = {
        step["uses"]
        for p in WORKFLOW.parent.glob("*.yml")
        if p.name != WORKFLOW.name
        for job in yaml.safe_load(p.read_text())["jobs"].values()
        for step in job.get("steps", [])
        if "uses" in step
    }
    assert set(uses) <= others, set(uses) - others


INPUTS_BASE = "https://github.com/ludachrish3/otto-sh/releases/download/ci-assets-kmodcov-inputs-2/"
CLANG_ARM64 = "clang-21_21.1.8___20251221032922_2078da43e25a-1_exp1_20251221153059.70_arm64.deb"


def test_an_input_is_fetched_from_the_inputs_release_only_and_verified(tmp_path, monkeypatch):
    served: "list[str]" = []

    def fake_download(url: str, dest: Path) -> None:
        served.append(url)
        dest.write_bytes(b"not the pinned bytes")

    monkeypatch.setattr(kmodcov_guests, "_download", fake_download)
    with pytest.raises(kmodcov_guests.AssetPinMismatch, match=CLANG_ARM64):
        kmodcov_guests.input_asset(CLANG_ARM64, cache=tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert served == [INPUTS_BASE + CLANG_ARM64], "one attempt, from the inputs release"
    with pytest.raises(KeyError, match="kg2616-64-config"):
        kmodcov_guests.input_asset("kg2616-64-config", cache=tmp_path)


def test_a_cached_input_matching_its_pin_is_used_without_a_fetch(tmp_path, monkeypatch):
    body = b"pinned input"
    pins = {**_pins(), "inputs": {"y.deb": hashlib.sha256(body).hexdigest()}}
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    monkeypatch.setattr(kmodcov_guests, "_download", lambda url, dest: pytest.fail(url))
    (tmp_path / "y.deb").write_bytes(body)
    assert kmodcov_guests.input_asset("y.deb", cache=tmp_path) == tmp_path / "y.deb"


def test_the_command_line_prints_the_verified_path(tmp_path, monkeypatch, capsys):
    body = b"pinned bytes"
    pins = {
        **_pins(),
        "assets": {"x.bin": hashlib.sha256(body).hexdigest()},
        "inputs": {"y.deb": hashlib.sha256(body).hexdigest()},
    }
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    monkeypatch.setattr(kmodcov_guests, "cache_dir", lambda: tmp_path)
    (tmp_path / "x.bin").write_bytes(body)
    (tmp_path / "y.deb").write_bytes(body)
    assert kmodcov_guests.main(["asset", "x.bin"]) == 0
    assert kmodcov_guests.main(["input", "y.deb"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        str(tmp_path / "x.bin"),
        str(tmp_path / "y.deb"),
    ]
    assert kmodcov_guests.main(["asset", "nope"]) == 1
    assert "nope" in capsys.readouterr().err


def test_the_command_line_prints_a_pin_without_fetching(monkeypatch, capsys):
    monkeypatch.setattr(kmodcov_guests, "_fetch", _refuse_download)
    name = "kg54-64-buildtree.tar.xz"
    assert kmodcov_guests.main(["pin", name]) == 0
    assert capsys.readouterr().out == f"{_pins()['assets'][name]}\n"
    assert kmodcov_guests.main(["pin", "nope"]) == 1
    assert "nope is not a pinned kmodcov guest asset" in capsys.readouterr().err


def _copy_outside_a_checkout(tmp_path: Path) -> Path:
    where = tmp_path / "loose"
    where.mkdir()
    (where / "kmodcov_guest_pins.json").write_bytes(PINS.read_bytes())
    copy = where / "kmodcov_guests.py"
    copy.write_bytes((ROOT / "tests/_fixtures/kmodcov_guests.py").read_bytes())
    return copy


def test_a_command_that_needs_no_recipe_runs_outside_a_checkout(tmp_path):
    copy = _copy_outside_a_checkout(tmp_path)
    done = subprocess.run(
        [sys.executable, "-I", str(copy), "input", "no/such-input"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=tmp_path,
    )
    assert done.returncode == 1, done.stderr
    assert "is not a pinned kmodcov guest input" in done.stderr


def test_a_missing_recipe_is_an_error_naming_what_was_looked_for_and_from_where(tmp_path):
    copy = _copy_outside_a_checkout(tmp_path)
    probe = (
        "import runpy, sys\n"
        f"ns = runpy.run_path({str(copy)!r})\n"
        "try:\n"
        "    ns['load_guest_recipe']()\n"
        "except RuntimeError as exc:\n"
        "    sys.stderr.write(str(exc))\n"
        "    sys.exit(3)\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=ROOT,  # a checkout as the cwd must not be read instead
    )
    assert done.returncode == 3, done.stderr
    assert "scripts/kmodcov_guests/recipe.json" in done.stderr
    assert str(copy.parent) in done.stderr


def test_an_empty_recipe_is_used_not_replaced_by_the_real_one():
    with pytest.raises(KeyError):
        kmodcov_guests.word_of("kg2616-32", {})
    with pytest.raises(KeyError):
        kmodcov_guests.release_of("kg2616-32", {})


def test_no_guest_id_is_written_into_the_workflow():
    assert not re.search(r"\bkg\d{2,4}-(32|64)\b", WORKFLOW.read_text())


def _validate(
    tmp_path: Path, only: str, release: str, ref: str = "refs/heads/main"
) -> subprocess.CompletedProcess:
    run = _step("Validate the dispatch inputs")["run"]
    env = {
        "PATH": os.environ["PATH"],
        "ONLY": only,
        "RELEASE_NUMBER": release,
        "INPUTS_RELEASE_NUMBER": _pins()["inputs_release"].rsplit("-", 1)[1],
        "PINS": str(PINS.relative_to(ROOT)),
        "GITHUB_ENV": str(tmp_path / "env"),
        "GITHUB_REF": ref,
    }
    return subprocess.run(
        ["bash", "-c", run], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "only",
    [
        " ",
        "--",
        "--help",
        "kg54-64;rm",
        "kg54-64  kg44-64",
        "KG54-64",
        "kg54-64 ",
        " kg54-64",
        "kg54-64\nkg44-64",
        "kg9999-64",
        "kg54-64-gcov-gcov",
    ],
)
def test_a_bad_probe_list_fails_the_first_step(tmp_path, only):
    assert _validate(tmp_path, only, "").returncode != 0


def test_a_good_probe_and_a_release_pass_and_cannot_mix(tmp_path):
    assert _validate(tmp_path, "kg54-64 kg515-32-gcov", "").returncode == 0
    assert _validate(tmp_path, "", "2").returncode == 0
    assert _validate(tmp_path, "kg54-64", "2").returncode != 0
    assert _validate(tmp_path, "", "").returncode != 0


_BRANCHES = ["refs/heads/some-branch", "refs/heads/main-2", "refs/tags/main", "refs/pull/1/merge"]


@pytest.mark.parametrize("ref", _BRANCHES)
def test_release_mode_is_refused_on_any_ref_but_main(tmp_path, ref):
    done = _validate(tmp_path, "", "4", ref)
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        (
            f"release mode runs on main only, not on {ref}: to probe a branch, "
            "set only and leave release_number empty"
        )
    ]
    assert not (tmp_path / "env").exists(), "the refused run named its release"


@pytest.mark.parametrize("ref", ["refs/heads/main", *_BRANCHES])
def test_a_probe_runs_on_any_ref(tmp_path, ref):
    done = _validate(tmp_path, "kg54-64", "", ref)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    ("release", "accepted"),
    [("999999", True), ("1000000", False), ("1" + "0" * 19, False), ("0", False), ("04", False)],
)
def test_the_first_step_bounds_the_release_number(tmp_path, release, accepted):
    done = _validate(tmp_path, "", release)
    assert (done.returncode == 0) is accepted, done.stderr
    if not accepted:
        assert "release_number must be an integer from 1 to 999999" in done.stderr


def test_the_probe_never_reaches_a_release_and_release_mode_builds_only_the_plan():
    env = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["env"]
    assert env["ONLY"] == "${{ inputs.only }}"
    assert next(s for s in _steps() if "run" in s)["name"] == "Validate the dispatch inputs"
    for name in (
        "Refuse a release number already used",
        "Upload as a draft release (the owner publishes it)",
        "Check the shared userland against its release 1 pins",
    ):
        assert _step(name)["if"] == "env.ONLY == ''"
    for step in _steps():
        if "gh release create" in step.get("run", "") or "releases" in step.get("run", ""):
            assert step.get("if") == "env.ONLY == ''", step["name"]
    resolve = _step("Resolve the guests")["run"]
    assert "$RUNNER_TEMP/plan/" in resolve
    assert "$RUNNER_TEMP/assets" not in resolve
    assert env["OTTO_KMODCOV_NO_PULL"] == "1"


def test_the_logs_are_kept_as_a_workflow_artifact_only():
    keep = _step("Keep the logs")
    assert keep["uses"].startswith("actions/upload-artifact@")
    assert keep["if"] == "always()"
    assert keep["with"]["path"] == "${{ runner.temp }}/out/*.log"


def _smoke_with_a_stub_builder(tmp_path: Path, ids: "list[str]", failing: "set[str]") -> tuple:
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "ids").write_text("".join(f"{i}\n" for i in ids))
    ran = tmp_path / "ran"
    _stub(
        tmp_path / "bin",
        "uv",
        f'echo "$6" >> "{ran}"\ncase " {" ".join(sorted(failing))} " in *" $6 "*) exit 1;; esac\n',
    )
    done = _run_step("Smoke the guests", tmp_path, ROOT)
    return done, ran.read_text().split()


def test_the_smoke_step_smokes_every_guest_then_fails_naming_the_ones_that_failed(tmp_path):
    done, ran = _smoke_with_a_stub_builder(
        tmp_path, ["kg54-64", "kg617-64", "kg515-32"], {"kg54-64", "kg515-32"}
    )
    assert ran == ["kg54-64", "kg617-64", "kg515-32"]
    assert done.returncode != 0
    assert "kg54-64 kg515-32" in done.stderr
    assert "kg617-64" not in done.stderr


def test_the_smoke_step_passes_when_every_guest_does(tmp_path):
    done, ran = _smoke_with_a_stub_builder(tmp_path, ["kg54-64", "kg617-64"], set())
    assert ran == ["kg54-64", "kg617-64"]
    assert done.returncode == 0, done.stderr


def test_a_probe_keeps_the_built_images_for_three_days_and_a_release_keeps_none_new():
    stage = _step("Stage the probe images")
    keep = _step("Keep the probe images")
    assert stage["if"] == keep["if"] == "always() && env.ONLY != ''"
    assert keep["uses"].startswith("actions/upload-artifact@")
    assert keep["with"]["name"] == "kmodcov-guest-probe-images"
    assert keep["with"]["retention-days"] == 3
    assert keep["with"]["if-no-files-found"] == "warn"
    assert keep["with"]["path"] == "${{ runner.temp }}/probe/*"
    assert [s["with"]["name"] for s in _steps() if "upload-artifact" in s.get("uses", "")] == [
        "kmodcov-guest-probe-images",
        "kmodcov-guest-logs",
    ]


def _stage(tmp_path: Path, ids: "list[str]", present: "list[str]") -> tuple:
    """Run the staging step with a stub builder that names a guest's initramfs by its word size."""
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "ids").write_text("".join(f"{i}\n" for i in ids))
    for name in present:
        (out / name).write_bytes(b"x")
    _stub(
        tmp_path / "bin",
        "uv",
        'id=${@: -1}\necho "$id.bzImage"\necho "initramfs-${id##*-}.cpio.gz"\n'
        'echo "userland-source-${id##*-}.tar.xz"\n',
    )
    done = _run_step("Stage the probe images", tmp_path, ROOT)
    staged = (
        sorted(p.name for p in (tmp_path / "probe").iterdir())
        if (tmp_path / "probe").is_dir()
        else []
    )
    return done, staged


def test_the_staged_probe_images_are_what_a_local_smoke_reads(tmp_path):
    done, staged = _stage(
        tmp_path,
        ["kg54-64", "kg617-64"],
        [
            "kg54-64.bzImage",
            "kg54-64-buildtree.tar.xz",
            "kg54-64-config",
            "kg54-64-build.log",
            "initramfs-64.cpio.gz",
            "userland-source-64.tar.xz",
        ],
    )
    assert done.returncode == 0, done.stderr
    # kg617-64 did not build: nothing of it is there, and that is not an error.
    assert staged == ["initramfs-64.cpio.gz", "kg54-64-buildtree.tar.xz", "kg54-64.bzImage"]


def test_a_guest_whose_build_tree_is_missing_is_not_staged(tmp_path):
    done, staged = _stage(tmp_path, ["kg54-64"], ["kg54-64.bzImage", "initramfs-64.cpio.gz"])
    assert done.returncode == 0, done.stderr
    assert staged == []


def test_an_initramfs_is_staged_only_for_a_word_size_a_staged_guest_needs(tmp_path):
    done, staged = _stage(
        tmp_path,
        ["kg54-64", "kg617-64", "kg515-32"],
        [
            "kg54-64.bzImage",
            "kg54-64-buildtree.tar.xz",
            "kg617-64.bzImage",
            "kg617-64-buildtree.tar.xz",
            "kg515-32.bzImage",
            "initramfs-64.cpio.gz",
            "initramfs-32.cpio.gz",
        ],
    )
    assert done.returncode == 0, done.stderr
    assert staged == [
        "initramfs-64.cpio.gz",
        "kg54-64-buildtree.tar.xz",
        "kg54-64.bzImage",
        "kg617-64-buildtree.tar.xz",
        "kg617-64.bzImage",
    ]


def test_a_guest_without_its_initramfs_is_not_staged(tmp_path):
    done, staged = _stage(tmp_path, ["kg54-64"], ["kg54-64.bzImage", "kg54-64-buildtree.tar.xz"])
    assert done.returncode == 0, done.stderr
    assert staged == []


@pytest.mark.parametrize("plan", ["absent", "empty"])
def test_staging_with_no_plan_does_nothing_and_succeeds(tmp_path, plan):
    if plan == "empty":
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan" / "ids").write_text("")
    done = _run_step("Stage the probe images", tmp_path, ROOT)
    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "probe").exists() or not list((tmp_path / "probe").iterdir())


def test_the_probe_images_are_staged_before_they_are_uploaded():
    names = [s.get("name") for s in _steps()]
    assert names.index("Stage the probe images") < names.index("Keep the probe images")


def _stub(bin_dir: Path, name: str, body: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / name).write_text("#!/bin/bash\n" + body)
    (bin_dir / name).chmod(0o755)


def _run_step(name: str, tmp_path: Path, cwd: Path, **env: str) -> subprocess.CompletedProcess:
    full = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    full.update(env)
    return subprocess.run(
        ["bash", "-c", _step(name)["run"]],
        cwd=cwd,
        env=full,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("only", "first_call"),
    [("", "ids --unpublished"), ("kg54-64 kg44-64", "ids kg54-64 kg44-64")],
)
def test_release_mode_resolves_the_builders_plan_and_a_probe_its_own(tmp_path, only, first_call):
    calls = tmp_path / "calls"
    # A uv that records each call and answers like the builder would for one 64-bit guest.
    _stub(
        tmp_path / "bin",
        "uv",
        f'echo "${{*:5}}" >> "{calls}"\n'
        'case "$5" in ids) echo kg54-64;; columns) echo 5.4-amd64;;\n'
        "  assets) echo kg54-64.bzImage\n"
        '    if [ "$6" = --with-userland ]; then echo initramfs-64.cpio.gz; fi;;\n'
        "esac\n",
    )
    done = _run_step("Resolve the guests", tmp_path, ROOT, ONLY=only)
    assert done.returncode == 0, done.stderr
    assert calls.read_text().splitlines()[0] == first_call
    assert (tmp_path / "plan" / "userland").read_text().split() == ["initramfs-64.cpio.gz"]


def _load_inputs(tmp_path: Path, manifest: "list[str]", files: "list[str]") -> None:
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "ubuntu-20.04-amd64.docker.tar.xz").write_bytes(b"")
    (inputs / "MANIFEST.tsv").write_text("".join(row + "\n" for row in manifest))
    for name in files:
        (inputs / name).write_bytes(b"deb")
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "columns").write_text("5.4-amd64\n")
    _stub(tmp_path / "bin", "xz", "true\n")
    _stub(tmp_path / "bin", "docker", "cat > /dev/null\n")
    work = tmp_path / "work"
    (work / "scripts").mkdir(parents=True)
    _stub(
        work / "scripts",
        "provision_kmodcov_kernels.sh",
        f'[ "$1" = --list ] || echo "$OTTO_KMODCOV_NO_PULL $1" >> "{tmp_path}/provisioned"\n',
    )
    shutil.copy2(ROOT / "scripts" / "stage_kmodcov_inputs.sh", work / "scripts")


_ROW = "a_1.deb\tsha\thttps://example.invalid/pool/a_1~x.deb\tscripts/kmodcov_guests/toolchains/5.4-amd64.debs"


def _load(tmp_path: Path) -> subprocess.CompletedProcess:
    return _run_step(
        "Load the pinned build images and the compiler debs",
        tmp_path,
        tmp_path / "work",
        OTTO_KMODCOV_KERNELS_DIR=str(tmp_path / "kernels"),
        INPUTS_RELEASE="ci-assets-kmodcov-inputs-1",
    )


def test_the_load_step_gives_the_shared_script_the_whole_release_and_the_plans_columns():
    """The steps of it are in the script, which the lane of an old kernel runs too: none is here."""
    run = _step("Load the pinned build images and the compiler debs")["run"]
    assert [line for line in run.splitlines() if not line.startswith("#")] == [
        "set -euo pipefail",
        'mapfile -t columns < "$RUNNER_TEMP/plan/columns"',
        'scripts/stage_kmodcov_inputs.sh columns "$RUNNER_TEMP/inputs" "${columns[@]}"',
    ]


def test_the_load_step_copies_a_columns_debs_under_their_upstream_names(tmp_path):
    _load_inputs(tmp_path, [_ROW], ["a_1.deb"])
    done = _load(tmp_path)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "kernels" / "5.4-amd64" / "_downloads" / "a_1~x.deb").read_bytes() == b"deb"
    assert (tmp_path / "provisioned").read_text() == "1 5.4-amd64\n"


def test_the_load_step_fails_for_a_column_with_no_manifest_row(tmp_path):
    other = _ROW.replace("5.4-amd64.debs", "4.4-amd64.debs")
    _load_inputs(tmp_path, [other], ["a_1.deb"])
    done = _load(tmp_path)
    assert done.returncode != 0
    assert "5.4-amd64: no MANIFEST.tsv row" in done.stderr
    assert not (tmp_path / "provisioned").exists()


def test_the_load_step_fails_for_a_row_naming_a_file_not_among_the_inputs(tmp_path):
    _load_inputs(tmp_path, [_ROW], [])
    done = _load(tmp_path)
    assert done.returncode != 0
    assert "names a_1.deb, which is not among the verified inputs" in done.stderr
    assert not (tmp_path / "provisioned").exists()


def _check_userland(tmp_path: Path, built: "dict[str, bytes]", names: "list[str]"):
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "userland").write_text("".join(n + "\n" for n in names))
    out = tmp_path / "out"
    out.mkdir()
    for name, body in built.items():
        (out / name).write_bytes(body)
    pins = tmp_path / "pins.json"
    pins.write_text(
        json.dumps({"assets": {n: hashlib.sha256(b"pinned").hexdigest() for n in names}})
    )
    return _run_step(
        "Check the shared userland against its release 1 pins", tmp_path, ROOT, PINS=str(pins)
    )


_SHARED = ["initramfs-64.cpio.gz", "userland-source-64.tar.xz"]


def test_the_userland_check_passes_when_every_planned_file_equals_its_pin(tmp_path):
    done = _check_userland(tmp_path, dict.fromkeys(_SHARED, b"pinned"), _SHARED)
    assert done.returncode == 0, done.stderr


def test_the_userland_check_requires_every_planned_file(tmp_path):
    done = _check_userland(tmp_path, {_SHARED[0]: b"pinned"}, _SHARED)
    assert done.returncode != 0
    assert "userland-source-64.tar.xz was not rebuilt" in done.stderr


def test_the_userland_check_refuses_a_file_that_is_not_its_pin(tmp_path):
    done = _check_userland(tmp_path, {_SHARED[0]: b"pinned", _SHARED[1]: b"drifted"}, _SHARED)
    assert done.returncode != 0
    assert "userland-source-64.tar.xz rebuilt as" in done.stderr


def test_the_userland_check_refuses_an_empty_plan(tmp_path):
    assert _check_userland(tmp_path, {}, []).returncode != 0


def test_the_build_and_the_smoke_run_mirror_only():
    """The switch is job-wide, so the builder's fetches, BusyBox and docker runs see it."""
    env = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["env"]
    assert env["OTTO_KMODCOV_NO_PULL"] == "1"
    for name in ("Build the guests", "Smoke the guests"):
        assert "OTTO_KMODCOV_NO_PULL" not in _step(name).get("env", {}), name
        assert "OTTO_KMODCOV_NO_PULL" not in _step(name)["run"], name


# Two guests releases: release 1 holds the 2.6 guests, a draft release 2 one new guest.
_RELEASES_JSON = [
    {
        "tag_name": "ci-assets-kmodcov-guests-1",
        "assets": [{"name": "kg2616-64.bzImage"}, {"name": "initramfs-64.cpio.gz"}],
    },
    {"tag_name": "ci-assets-kmodcov-guests-2", "assets": [{"name": "kg54-64.bzImage"}]},
    {"tag_name": "ci-assets-kmodcov-inputs-1", "assets": [{"name": "kg44-64.bzImage"}]},
]


def _republish_guard(
    tmp_path: Path,
    step: str,
    planned: "list[str]",
    gh_fails: bool = False,
    releases: "list[dict] | None" = None,
    pins: "dict | None" = None,
    target: str = "ci-assets-kmodcov-guests-3",
):
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "assets").write_text("".join(n + "\n" for n in planned))
    (tmp_path / "out").mkdir()
    for name in planned:
        (tmp_path / "out" / name).write_bytes(b"built")
    listing = tmp_path / "releases.json"
    listing.write_text(json.dumps(_RELEASES_JSON if releases is None else releases))
    pin_file = tmp_path / "pins.json"
    pin_file.write_text(json.dumps(pins or {"release": "ci-assets-kmodcov-guests-1"}))
    calls = tmp_path / "gh-calls"
    # A gh that answers `api --paginate ... --jq F` with jq over the fixture, and records
    # every call; `release create` is recorded and succeeds.
    _stub(
        tmp_path / "bin",
        "gh",
        f'echo "$*" >> "{calls}"\n'
        + ('[ "$1" != api ] || exit 1\n' if gh_fails else "")
        + 'if [ "$1" = api ]; then\n'
        '  while [ "$#" -gt 0 ] && [ "$1" != --jq ]; do shift; done\n'
        f'  jq -r "$2" "{listing}"; exit\n'
        "fi\n",
    )
    done = _run_step(
        step,
        tmp_path,
        ROOT,
        GITHUB_REPOSITORY="owner/project",
        PINS=str(pin_file),
        RELEASE=target,
        INPUTS_RELEASE="ci-assets-kmodcov-inputs-1",
        GITHUB_SHA="0" * 40,
    )
    return done, calls.read_text() if calls.exists() else ""


_GUARDED = [
    "Refuse guests already in a guests release",
    "Upload as a draft release (the owner publishes it)",
]


@pytest.mark.parametrize("step", _GUARDED)
def test_a_planned_asset_already_in_a_guests_release_is_refused(tmp_path, step):
    done, calls = _republish_guard(tmp_path, step, ["kg44-64.bzImage", "kg54-64.bzImage"])
    assert done.returncode != 0
    assert "kg54-64.bzImage is already in ci-assets-kmodcov-guests-2" in done.stderr
    assert "release create" not in calls


@pytest.mark.parametrize("step", _GUARDED)
def test_planned_assets_in_no_guests_release_pass(tmp_path, step):
    # kg44-64.bzImage is in a release, but not a guests release.
    done, calls = _republish_guard(tmp_path, step, ["kg44-64.bzImage", "kg617-64.bzImage"])
    assert done.returncode == 0, done.stderr
    assert ("release create" in calls) == step.startswith("Upload")


@pytest.mark.parametrize("step", _GUARDED)
def test_a_failed_release_listing_fails_never_reads_as_absent(tmp_path, step):
    done, calls = _republish_guard(tmp_path, step, ["kg617-64.bzImage"], gh_fails=True)
    assert done.returncode != 0
    assert "release create" not in calls


@pytest.mark.parametrize("step", _GUARDED)
@pytest.mark.parametrize(
    "releases",
    [
        [],
        [r for r in _RELEASES_JSON if r["tag_name"] != "ci-assets-kmodcov-guests-1"],
        [{"tag_name": "ci-assets-kmodcov-guests-1", "assets": []}],
    ],
    ids=["empty", "no-pinned-release", "pinned-release-without-assets"],
)
def test_a_listing_without_the_pinned_release_fails(tmp_path, step, releases):
    done, calls = _republish_guard(tmp_path, step, ["kg617-64.bzImage"], releases=releases)
    assert done.returncode != 0
    assert "does not show ci-assets-kmodcov-guests-1" in done.stderr
    assert "release create" not in calls


def _guard_a_rebuild(
    tmp_path: Path,
    step: str,
    planned: "list[str]",
    listed: "dict[str, str]",
    held: "dict[str, list[str]]",
) -> tuple:
    """Run *step* for *planned* with *listed* on the rebuild list, each guest pinned as listed.

    *held* names the guests each release's assets are from, by release number; a release
    ``guests-1`` with the shared userland is always there. The run is for ``guests-20``.
    """
    recipe = load_recipe()
    prefix = "ci-assets-kmodcov-guests-"
    held = {"1": [], **held}
    releases = [
        {
            "tag_name": f"{prefix}{number}",
            "draft": number == list(held)[-1],
            "assets": [
                {"name": n}
                for n in ["initramfs-64.cpio.gz", *guest_assets(gids, recipe, with_userland=False)]
            ],
        }
        for number, gids in held.items()
    ]
    pins = {
        "release": f"{prefix}1",
        "asset_release": {
            name: f"{prefix}{number}"
            for gid, number in listed.items()
            if number != "1"
            for name in guest_assets([gid], recipe, with_userland=False)
        },
        "rebuild": {gid: f"{prefix}{number}" for gid, number in listed.items()},
    }
    names = guest_assets(planned, recipe, with_userland=False)
    return _republish_guard(
        tmp_path, step, names, releases=releases, pins=pins, target=f"{prefix}20"
    )


_PAIR = ["kg54-64", "kg54-64-gcov"]


@pytest.mark.parametrize("step", _GUARDED)
@pytest.mark.parametrize(
    ("listed", "held"),
    [
        (dict.fromkeys(_PAIR, "2"), {"2": _PAIR}),
        (dict.fromkeys(_PAIR, "1"), {"1": _PAIR}),
        (dict.fromkeys(_PAIR, "4"), {"2": _PAIR, "4": _PAIR}),
        (dict.fromkeys(_PAIR, "10"), {"9": _PAIR, "10": _PAIR}),
    ],
    ids=["first", "from-the-default-release", "second", "second-from-ten"],
)
def test_a_listed_guests_rebuild_passes_the_guard(tmp_path, step, listed, held):
    done, calls = _guard_a_rebuild(tmp_path, step, [*_PAIR, "kg617-64"], listed, held)
    assert done.returncode == 0, done.stderr
    assert ("release create" in calls) == step.startswith("Upload")


@pytest.mark.parametrize("step", _GUARDED)
@pytest.mark.parametrize(("pinned", "later"), [("2", "4"), ("9", "10")])
def test_a_rebuild_a_later_draft_already_holds_is_refused(tmp_path, step, pinned, later):
    done, calls = _guard_a_rebuild(
        tmp_path, step, ["kg54-64"], {"kg54-64": pinned}, {pinned: ["kg54-64"], later: ["kg54-64"]}
    )
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        f"{name} is already in ci-assets-kmodcov-guests-{later}, after "
        f"ci-assets-kmodcov-guests-{pinned}, the release it is pinned to: it is rebuilt already"
        for name in guest_assets(["kg54-64"], load_recipe(), with_userland=False)
    ]
    assert "release create" not in calls


@pytest.mark.parametrize("step", _GUARDED)
def test_an_unlisted_published_guest_is_refused_beside_a_listed_one(tmp_path, step):
    # kg54-64-gcov's names begin with kg54-64's id: only exact asset names are let through.
    done, calls = _guard_a_rebuild(tmp_path, step, _PAIR, {"kg54-64": "2"}, {"2": _PAIR})
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        f"{name} is already in ci-assets-kmodcov-guests-2: "
        "a published guest is uploaded again only from the rebuild list"
        for name in guest_assets(["kg54-64-gcov"], load_recipe(), with_userland=False)
    ]
    assert "release create" not in calls


@pytest.mark.parametrize("step", _GUARDED)
def test_a_listed_guest_its_pinned_release_does_not_hold_is_refused(tmp_path, step):
    done, calls = _guard_a_rebuild(
        tmp_path, step, ["kg54-64"], {"kg54-64": "3"}, {"2": ["kg54-64"], "3": ["kg617-64"]}
    )
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        f"{name} is listed for a rebuild but ci-assets-kmodcov-guests-3, "
        "the release it is pinned to, does not hold it"
        for name in guest_assets(["kg54-64"], load_recipe(), with_userland=False)
    ]
    assert "release create" not in calls


@pytest.mark.parametrize("step", _GUARDED)
def test_a_rebuild_held_by_a_release_with_no_number_is_refused(tmp_path, step):
    done, calls = _guard_a_rebuild(
        tmp_path, step, ["kg54-64"], {"kg54-64": "2"}, {"2": ["kg54-64"], "x": ["kg54-64"]}
    )
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        f"{name} is already in ci-assets-kmodcov-guests-x, a guests release with no number"
        for name in guest_assets(["kg54-64"], load_recipe(), with_userland=False)
    ]
    assert "release create" not in calls


_NUMBERED = [
    "Refuse a release number already used",
    "Upload as a draft release (the owner publishes it)",
]


def _number_check(
    tmp_path: Path, step: str, number: str, existing: "dict[str, bool]", gh_fails: bool = False
) -> tuple:
    """Run *step* for guests release *number*; *existing* maps each other one to its draft flag."""
    prefix = "ci-assets-kmodcov-guests-"
    releases = [
        {
            "tag_name": f"{prefix}{n}",
            "draft": draft,
            "assets": [{"name": "initramfs-64.cpio.gz"}],
        }
        for n, draft in {"1": False, **existing}.items()
    ]
    releases.append({"tag_name": "ci-assets-kmodcov-inputs-30", "draft": False, "assets": []})
    return _republish_guard(
        tmp_path,
        step,
        ["kg617-64.bzImage"],
        gh_fails=gh_fails,
        releases=releases,
        target=f"{prefix}{number}",
    )


@pytest.mark.parametrize("step", _NUMBERED)
@pytest.mark.parametrize(
    ("number", "existing"),
    [
        ("6", {"5": False}),
        ("6", {"5": True}),
        ("10", {"9": False}),
        ("6", {"x": False}),
        ("999999", {"99999": False}),
    ],
    ids=["after-published", "after-a-draft", "ten-after-nine", "an-unnumbered-tag", "six-digits"],
)
def test_a_number_higher_than_every_guests_release_passes(tmp_path, step, number, existing):
    done, calls = _number_check(tmp_path, step, number, existing)
    assert done.returncode == 0, done.stderr
    assert ("release create" in calls) == step.startswith("Upload")


@pytest.mark.parametrize("step", _NUMBERED)
@pytest.mark.parametrize(
    ("number", "existing", "highest"),
    [("4", {"5": False}, "5"), ("4", {"5": True}, "5"), ("9", {"10": False, "2": False}, "10")],
    ids=["below-published", "below-a-draft", "nine-below-ten"],
)
def test_a_number_below_a_guests_release_is_refused(tmp_path, step, number, existing, highest):
    done, calls = _number_check(tmp_path, step, number, existing)
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        (
            f"ci-assets-kmodcov-guests-{number} is not after ci-assets-kmodcov-guests-{highest}: "
            "use a number higher than every guests release, drafts included"
        )
    ]
    assert "release create" not in calls


@pytest.mark.parametrize("step", _NUMBERED)
@pytest.mark.parametrize("draft", [False, True])
def test_a_number_a_release_already_has_is_refused(tmp_path, step, draft):
    done, calls = _number_check(tmp_path, step, "5", {"5": draft})
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        (
            "ci-assets-kmodcov-guests-5 already exists and a release is never replaced: "
            "use a number higher than every guests release, drafts included"
        )
    ]
    assert "release create" not in calls


@pytest.mark.parametrize("step", _NUMBERED)
def test_a_requested_number_of_more_than_six_digits_is_refused(tmp_path, step):
    number = "1" + "0" * 19
    done, calls = _number_check(tmp_path, step, number, {"5": False})
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        (
            f"ci-assets-kmodcov-guests-{number} is not ci-assets-kmodcov-guests-<n> "
            "with n from 1 to 999999"
        )
    ]
    assert "release create" not in calls


@pytest.mark.parametrize("step", [_NUMBERED[0], *_GUARDED])
@pytest.mark.parametrize("number", ["1000000", "9007199254740993", "1" + "0" * 19])
def test_an_existing_number_of_more_than_six_digits_is_refused_not_compared(tmp_path, step, number):
    done, calls = _number_check(tmp_path, step, "6", {number: False, "5": False})
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        (
            f"ci-assets-kmodcov-guests-{number} has a number of more than six digits: "
            "refusing to compare it"
        )
    ]
    assert "release create" not in calls


@pytest.mark.parametrize(
    "releases",
    [[], [{"tag_name": "ci-assets-kmodcov-inputs-30", "assets": []}]],
    ids=["empty", "no-guests-release"],
)
def test_a_listing_with_no_guests_release_fails_the_number_check(tmp_path, releases):
    done, _ = _republish_guard(tmp_path, _NUMBERED[0], ["kg617-64.bzImage"], releases=releases)
    assert done.returncode != 0
    assert done.stderr.splitlines() == [
        "the release listing shows no guests release: refusing to read it as complete"
    ]


def test_a_failed_listing_fails_the_number_check(tmp_path):
    assert _number_check(tmp_path, _NUMBERED[0], "6", {}, gh_fails=True)[0].returncode != 0


@pytest.mark.parametrize(
    "guard", ["check_kmodcov_guests_unpublished.sh", "check_kmodcov_guests_release_number.sh"]
)
def test_each_guard_lists_every_page_of_the_releases(guard):
    """One page holds 30 releases: without the flag an older guests release would be missed."""
    code = [
        line
        for line in (ROOT / "scripts" / guard).read_text().splitlines()
        if not line.startswith("#")
    ]
    calls = [line for line in code if "gh " in line]
    assert len(calls) == 1, calls
    assert 'gh api --paginate "repos/$GITHUB_REPOSITORY/releases"' in calls[0]


def test_the_guard_names_the_four_assets_a_guest_publishes():
    text = (ROOT / "scripts" / "check_kmodcov_guests_unpublished.sh").read_text()
    (suffixes,) = re.findall(r"\(\$id \+ \(([^()]*)\)\) as \$name", text)
    assert tuple(json.loads(f"[{suffixes}]")) == kmodcov_guests.ASSET_SUFFIXES


def test_an_empty_plan_fails_the_guard(tmp_path):
    done, calls = _republish_guard(tmp_path, _GUARDED[0], [])
    assert done.returncode != 0
    assert "the plan names no asset" in done.stderr
    assert "api" not in calls


def test_both_steps_call_the_one_guard():
    for name in _GUARDED:
        run = _step(name)["run"]
        assert run.count('scripts/check_kmodcov_guests_unpublished.sh "$PINS"') == 1, name


def test_the_republish_guard_runs_before_the_build_and_before_the_draft():
    names = [s.get("name") for s in _steps()]
    guard = _step("Refuse guests already in a guests release")
    assert guard["if"] == "env.ONLY == ''"
    assert names.index("Resolve the guests") < names.index(guard["name"])
    assert names.index(guard["name"]) < names.index(
        "Load the pinned build images and the compiler debs"
    )
    upload = _step("Upload as a draft release (the owner publishes it)")["run"]
    assert upload.index("check_kmodcov_guests_unpublished.sh") < upload.index("gh release create")
