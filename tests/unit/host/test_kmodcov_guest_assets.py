"""The published old-kernel guest images: pins, the fetch helper and the rebuild workflow.

The guests themselves are built by ``scripts/build_kmodcov_guest_images.py``;
these tests pin what a test run may fetch, from where, and that a published
release is never replaced in place.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.build_kmodcov_guest_images import GUEST_IDS, load_recipe
from tests._fixtures import kmodcov_guests
from tests._fixtures.paths import CHECKOUT_ROOT

ROOT = CHECKOUT_ROOT
PINS = ROOT / "tests" / "_fixtures" / "kmodcov_guest_pins.json"
WORKFLOW = ROOT / ".github" / "workflows" / "kmodcov-guest-images.yml"
_FIVE_IDS = ("kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64")
_RELEASES = "https://github.com/ludachrish3/otto-sh/releases/download/"
RELEASE_BASE = f"{_RELEASES}ci-assets-kmodcov-guests-1/"
RELEASE_2_BASE = f"{_RELEASES}ci-assets-kmodcov-guests-2/"
RELEASE_3_BASE = f"{_RELEASES}ci-assets-kmodcov-guests-3/"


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
    later = pins["asset_release"]
    assert set(later.values()) == {"ci-assets-kmodcov-guests-2", "ci-assets-kmodcov-guests-3"}
    # Release 2 holds the 3.13 to 6.17 guests and their kernel-gcov twins (48 files),
    # release 3 the eleven plain guests (44 files); the five 2.6 guests and the
    # shared userland (24 files) stay in release 1.
    assert len(later) == 48 + 44
    assert len(pins["assets"]) - len(later) == 24
    for name in pins["assets"]:
        owners = [g for g in GUEST_IDS if name.startswith((f"{g}.", f"{g}-"))]
        gid = max(owners, key=len, default=None)
        if gid is None or gid in _FIVE_IDS:
            base = RELEASE_BASE
        elif gid.endswith("-plain"):
            base = RELEASE_3_BASE
        else:
            base = RELEASE_2_BASE
        assert (name in later) == (base != RELEASE_BASE), name
        assert kmodcov_guests.url_for(name) == base + name


def _steps() -> "list[dict]":
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["steps"]


def _step(name: str) -> dict:
    (step,) = [s for s in _steps() if s.get("name") == name]
    return step


def test_the_workflow_passes_the_binfmt_check_on_its_native_amd64_runner():
    """Provisioning refuses an amd64 column without a qemu-x86_64 binfmt handler; the hosted
    runner is x86_64 and needs none, so the workflow points the check at a path that exists."""
    env = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["env"]
    assert env["OTTO_KMODCOV_BINFMT_CHECK"] == "/dev/null"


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
    assert uses == [
        "actions/checkout@v7.0.1",
        "astral-sh/setup-uv@v10.4.2",
        "actions/upload-artifact@v7",
        "actions/upload-artifact@v7",
    ]
    others = "".join(
        p.read_text() for p in WORKFLOW.parent.glob("*.yml") if p.name != WORKFLOW.name
    )
    assert all(u in others for u in uses)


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


def _validate(tmp_path: Path, only: str, release: str) -> subprocess.CompletedProcess:
    run = _step("Validate the dispatch inputs")["run"]
    env = {
        "PATH": os.environ["PATH"],
        "ONLY": only,
        "RELEASE_NUMBER": release,
        "INPUTS_RELEASE_NUMBER": _pins()["inputs_release"].rsplit("-", 1)[1],
        "PINS": str(PINS.relative_to(ROOT)),
        "GITHUB_ENV": str(tmp_path / "env"),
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


def test_the_probe_never_reaches_a_release_and_release_mode_builds_only_unpublished_ids():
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
    assert (
        "OTTO_KMODCOV_NO_PULL=1"
        in _step("Load the pinned build images and the compiler debs")["run"]
    )


def test_the_logs_are_kept_as_a_workflow_artifact_only():
    keep = _step("Keep the logs")
    assert keep["uses"] == "actions/upload-artifact@v7"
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
    assert keep["uses"] == "actions/upload-artifact@v7"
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
def test_release_mode_resolves_the_unpublished_ids_and_a_probe_its_own(tmp_path, only, first_call):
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
        f'echo "$OTTO_KMODCOV_NO_PULL $1" >> "{tmp_path}/provisioned"\n',
    )


_ROW = "a_1.deb\tsha\thttps://example.invalid/pool/a_1~x.deb\tscripts/kmodcov_guests/toolchains/5.4-amd64.debs"


def _load(tmp_path: Path) -> subprocess.CompletedProcess:
    return _run_step(
        "Load the pinned build images and the compiler debs",
        tmp_path,
        tmp_path / "work",
        OTTO_KMODCOV_KERNELS_DIR=str(tmp_path / "kernels"),
        INPUTS_RELEASE="ci-assets-kmodcov-inputs-1",
    )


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
):
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "assets").write_text("".join(n + "\n" for n in planned))
    (tmp_path / "out").mkdir()
    for name in planned:
        (tmp_path / "out" / name).write_bytes(b"built")
    listing = tmp_path / "releases.json"
    listing.write_text(json.dumps(_RELEASES_JSON if releases is None else releases))
    pins = tmp_path / "pins.json"
    pins.write_text(json.dumps({"release": "ci-assets-kmodcov-guests-1"}))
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
        PINS=str(pins),
        RELEASE="ci-assets-kmodcov-guests-3",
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
