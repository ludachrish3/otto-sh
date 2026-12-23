"""The guest builder's listing subcommands and where it takes BusyBox from.

The rebuild workflow reads its guest ids, build columns and asset names from
``ids``, ``columns`` and ``assets``; nothing here reaches docker or the network.
"""

import json
import re
import shutil
import subprocess

import pytest
import yaml

import scripts.build_kmodcov_guest_images as builder
from scripts.build_kmodcov_guest_images import GUEST_IDS, main
from tests._fixtures import busybox, kmodcov_guests
from tests._fixtures.busybox import BUSYBOX_MATRIX, BusyBoxDriftError
from tests._fixtures.kmodcov_guests import AWAITING_RELEASE
from tests._fixtures.kmodcov_published_all import RELEASE_1_ASSETS
from tests._fixtures.kmodcov_unmirrored import unmirrored_script
from tests._fixtures.paths import CHECKOUT_ROOT

PINS = CHECKOUT_ROOT / "tests" / "_fixtures" / "kmodcov_guest_pins.json"
WORKFLOW = CHECKOUT_ROOT / ".github" / "workflows" / "kmodcov-guest-images.yml"
RECIPE = CHECKOUT_ROOT / "scripts" / "kmodcov_guests" / "recipe.json"
_FIVE = ["kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64"]


def _pins() -> dict:
    return json.loads(PINS.read_text())


def _release(name: str):
    return next(r for r in BUSYBOX_MATRIX if r.filename == name)


def test_ids_lists_a_named_subset(capsys):
    assert main(["ids", "kg2616-64", "kg2625-32"]) == 0
    assert capsys.readouterr().out.split() == ["kg2616-64", "kg2625-32"]


def test_ids_refuses_an_unknown_id(capsys):
    assert main(["ids", "kg2699-64"]) == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert "kg2699-64 is not a guest id" in out.err


def test_ids_refuses_a_guest_whose_toolchain_is_not_mirrored(capsys, monkeypatch, tmp_path):
    # Every column is mirrored: the refusal is shown on a script copy whose 5.4-amd64 base
    # IDs read TO-FETCH again.
    copy = unmirrored_script(tmp_path, "5.4-amd64")
    real = builder.column_unready
    monkeypatch.setattr(builder, "column_unready", lambda c, script=copy: real(c, script))
    assert main(["ids", "kg54-64"]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert "5.4-amd64: its toolchain is not mirrored yet" in out.err


def test_unpublished_is_the_rebuild_list_once_every_id_is_pinned(capsys):
    assert main(["ids", "--unpublished"]) == 0
    listed = kmodcov_guests.rebuild_list()
    assert capsys.readouterr().out.split() == [g for g in GUEST_IDS if g in listed]
    assert not AWAITING_RELEASE
    assert list(builder.published_guests()) == list(GUEST_IDS)


def _repin(monkeypatch, rebuild: "dict[str, str]", unpinned: "tuple[str, ...]" = ()) -> None:
    pins = _pins()
    for name in builder.guest_assets(list(unpinned), builder.load_recipe(), with_userland=False):
        del pins["assets"][name]
    pins["rebuild"] = rebuild
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)


def _pinned_to(gid: str) -> str:
    pins = _pins()
    return pins["asset_release"].get(f"{gid}.bzImage", pins["release"])


def test_unpublished_is_the_unpinned_and_the_listed_guests_in_recipe_order(capsys, monkeypatch):
    listed = ("kg54-64-gcov", "kg54-64", "kg2625-32")
    _repin(monkeypatch, {g: _pinned_to(g) for g in listed}, unpinned=("kg313-64-plain",))
    assert main(["ids", "--unpublished"]) == 0
    assert capsys.readouterr().out.split() == [
        "kg2625-32",
        "kg313-64-plain",
        "kg54-64",
        "kg54-64-gcov",
    ]


def test_unpublished_refuses_a_rebuild_list_with_a_violation_and_prints_no_id(capsys, monkeypatch):
    _repin(
        monkeypatch,
        {"kg54-64": _pinned_to("kg54-64"), "kg9999-64": "ci-assets-kmodcov-guests-1"},
        unpinned=("kg313-64-plain",),
    )
    assert main(["ids", "--unpublished"]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err.splitlines() == [
        (
            "REFUSED: kg54-64 is on the rebuild list without its twin kg54-64-gcov: "
            "they are rebuilt together"
        ),
        "REFUSED: kg9999-64 is on the rebuild list but is not a guest of the build recipe",
    ]
    # A probe names its own guests: the list is not read for it.
    assert main(["ids", "kg44-64"]) == 0
    assert capsys.readouterr().out.split() == ["kg44-64"]


def test_columns_are_distinct_in_first_seen_order(capsys):
    assert main(["columns", "kg2616-64", "kg54-64", "kg54-64-gcov", "kg2632-64"]) == 0
    assert capsys.readouterr().out.split() == ["2.6.32", "5.4-amd64"]


def test_assets_of_a_32_bit_variant(capsys):
    assert main(["assets", "--with-userland", "kg515-32-gcov"]) == 0
    assert capsys.readouterr().out.split() == [
        "kg515-32-gcov.bzImage",
        "kg515-32-gcov-buildtree.tar.xz",
        "kg515-32-gcov-config",
        "kg515-32-gcov-source.tar.xz",
        "initramfs-32.cpio.gz",
        "userland-source-32.tar.xz",
    ]


def test_assets_of_every_guest_with_userland_are_the_pinned_assets(capsys):
    assert main(["assets", "--with-userland", *GUEST_IDS]) == 0
    assert sorted(capsys.readouterr().out.split()) == sorted(_pins()["assets"])
    assert len(GUEST_IDS) == 28


def test_assets_of_the_five_with_userland_are_the_first_release(capsys):
    assert main(["assets", "--with-userland", *_FIVE]) == 0
    assert sorted(capsys.readouterr().out.split()) == sorted(RELEASE_1_ASSETS)


def test_the_workflows_jq_id_list_is_the_builders():
    # The expression is read out of the workflow's own validation step, never retyped here.
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["steps"]
    run = next(s for s in steps if s.get("name") == "Validate the dispatch inputs")["run"]
    (expr,) = re.findall(
        r"jq -r '([^']*keys_unsorted[^']*)' scripts/kmodcov_guests/recipe.json", run
    )
    jq = shutil.which("jq")
    assert jq, "jq is not on PATH; apt install jq"
    out = subprocess.run(
        [jq, "-r", expr, str(RECIPE)], capture_output=True, text=True, check=True
    ).stdout
    assert out.split() == GUEST_IDS


def test_a_mirrored_busybox_is_selected_after_verification_and_nothing_is_fetched(
    tmp_path, monkeypatch
):
    release = _release("busybox-1.35.0-x86_64")
    mirror = tmp_path / "m"
    mirror.mkdir()
    (mirror / release.filename).write_bytes(b"pinned bytes")
    verified = []
    monkeypatch.setattr(builder, "verify_busybox", lambda r, path: verified.append(path))
    monkeypatch.setattr(
        builder, "busybox_binary", lambda r: pytest.fail("fetched instead of using the mirror")
    )
    assert (
        builder.select_busybox(release, [tmp_path / "empty", mirror]) == mirror / release.filename
    )
    assert verified == [mirror / release.filename]


def test_a_mirror_copy_that_fails_verification_falls_back(tmp_path, monkeypatch):
    release = _release("busybox-1.35.0-x86_64")
    mirror = tmp_path / "m"
    mirror.mkdir()
    (mirror / release.filename).write_bytes(b"other bytes")

    def bad(r, path):
        raise BusyBoxDriftError("sha256 mismatch")

    monkeypatch.setattr(builder, "verify_busybox", bad)
    monkeypatch.setattr(builder, "busybox_binary", lambda r: tmp_path / "from-cache")
    assert builder.select_busybox(release, [mirror]) == tmp_path / "from-cache"


def test_the_real_verification_refuses_bytes_that_are_not_the_pin(tmp_path):
    release = _release("busybox-1.35.0-x86_64")
    copy = tmp_path / release.filename
    copy.write_bytes(b"not busybox")
    with pytest.raises(BusyBoxDriftError):
        builder.verify_busybox(release, copy)


def test_a_mirror_copy_of_a_release_with_no_pin_is_not_used(tmp_path, monkeypatch):
    release = _release("busybox-1.35.0-x86_64")
    pins = {k: v for k, v in busybox._load_pins().items() if k != release.filename}
    monkeypatch.setattr(busybox, "_load_pins", lambda: pins)
    copy = tmp_path / release.filename
    copy.write_bytes(b"anything")
    with pytest.raises(BusyBoxDriftError, match="no pin"):
        builder.verify_busybox(release, copy)
    monkeypatch.setattr(builder, "busybox_binary", lambda r: tmp_path / "from-cache")
    assert builder.select_busybox(release, [tmp_path]) == tmp_path / "from-cache"


def _workflow_id_pattern() -> str:
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["steps"]
    run = next(s for s in steps if s.get("name") == "Validate the dispatch inputs")["run"]
    (pattern,) = re.findall(r'\[\[ "\$ONLY" =~ (\^.*\$) \]\]', run)
    return pattern


def test_the_workflow_accepts_plain_ids():
    pattern = re.compile(_workflow_id_pattern())
    assert pattern.fullmatch(" ".join(GUEST_IDS))
    for gid in GUEST_IDS:
        assert pattern.fullmatch(gid), gid
    assert pattern.fullmatch("kg2616-64-plain kg515-32-gcov")
    for bad in ("kg2616-64-plainx", "kg2616-64-debug", "kg2616-64 ", "kg2616-64-gcov-plain"):
        assert not pattern.fullmatch(bad), bad
