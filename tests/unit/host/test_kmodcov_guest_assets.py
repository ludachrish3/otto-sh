"""The published old-kernel guest images: pins, the fetch helper and the rebuild workflow.

The guests themselves are built by ``scripts/build_kmodcov_guest_images.py``;
these tests pin what a test run may fetch, from where, and that a published
release is never replaced in place.
"""

import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from scripts.build_kmodcov_guest_images import GUEST_IDS, load_recipe
from tests._fixtures import kmodcov_guests
from tests._fixtures.paths import CHECKOUT_ROOT

ROOT = CHECKOUT_ROOT
PINS = ROOT / "tests" / "_fixtures" / "kmodcov_guest_pins.json"
WORKFLOW = ROOT / ".github" / "workflows" / "kmodcov-guest-images.yml"
RELEASE_BASE = (
    "https://github.com/ludachrish3/otto-sh/releases/download/ci-assets-kmodcov-guests-1/"
)


def _pins() -> dict:
    return json.loads(PINS.read_text())


def test_pins_cover_every_recipe_output():
    recipe = load_recipe()
    words = sorted({"32" if k["arch"] == "i386" else "64" for k in recipe["kernels"].values()})
    expected = {
        name
        for gid in recipe["kernels"]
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
    assert kmodcov_guests.GUESTS == tuple(GUEST_IDS) == tuple(recipe["kernels"])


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
    assert pins["inputs_release"] == "ci-assets-kmodcov-inputs-1"
    for name in pins["assets"]:
        assert kmodcov_guests.url_for(name) == RELEASE_BASE + name


def _steps() -> "list[dict]":
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["steps"]


def _step(name: str) -> dict:
    (step,) = [s for s in _steps() if s.get("name") == name]
    return step


def test_assets_are_never_replaced_in_place():
    pins = _pins()
    assert re.fullmatch(r"ci-assets-kmodcov-guests-[1-9][0-9]*", pins["release"])
    assert re.fullmatch(r"ci-assets-kmodcov-inputs-[1-9][0-9]*", pins["inputs_release"])
    steps = _steps()
    names = [s.get("name") for s in steps]
    guard = _step("Refuse a release number already used")["run"]
    # The guard lists every release (drafts too), and a match exits non-zero in the same step.
    assert 'gh api --paginate "repos/$GITHUB_REPOSITORY/releases"' in guard
    assert re.search(r'if grep -qxF "\$RELEASE" [^\n]+; then\n[^\n]*\n\s*exit 1\n\s*fi', guard), (
        guard
    )
    assert "|| true" not in guard
    upload = _step("Upload as a draft release (the owner publishes it)")["run"]
    assert names.index("Refuse a release number already used") < names.index(
        "Upload as a draft release (the owner publishes it)"
    )
    assert re.search(r"if grep -qxF \"\$RELEASE\" [^\n]+; then\n[^\n]*\n\s*exit 1", upload)
    assert upload.index("grep -qxF") < upload.index("gh release create")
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
    assert '[[ "$RELEASE_NUMBER" =~ ^[1-9][0-9]*$ ]]' in first["run"]
    assert '[[ "$INPUTS_RELEASE_NUMBER" =~ ^[1-9][0-9]*$ ]]' in first["run"]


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
    assert uses == ["actions/checkout@v7.0.1", "astral-sh/setup-uv@v10.4.2"]
    others = "".join(
        p.read_text() for p in WORKFLOW.parent.glob("*.yml") if p.name != WORKFLOW.name
    )
    assert all(u in others for u in uses)


INPUTS_BASE = "https://github.com/ludachrish3/otto-sh/releases/download/ci-assets-kmodcov-inputs-1/"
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
