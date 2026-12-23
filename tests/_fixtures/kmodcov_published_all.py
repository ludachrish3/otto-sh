"""Pin files for the two publication states the guest projections are checked in.

``published_all`` makes every guest of the build recipe read as published: it lays
placeholder assets of any recipe guest the pins do not name over the real pins, so
a recipe guest added before its release still shows what each projection of the
guest-tree inventory becomes once it is published. ``published_five`` is the state
before the newer guests' release: only what the first release holds (the five 2.6
guests and the shared userland), from data of its own, so a guest rebuilt into a later
release does not change it. Neither touches ``kmodcov_guest_pins.json``, and nothing is fetched.
"""

import pytest

from tests._fixtures import kmodcov_guests

_PLACEHOLDER = "0" * 64

RELEASE_1_ASSETS = {
    "initramfs-32.cpio.gz": "fbd63eae41f4b86b481652522a2c948c0417bc223035ea9e08bac291cef8946c",
    "initramfs-64.cpio.gz": "b9b16ac641654a894141d0ae8d930fb30f39f8479af2f45785ef78d6b1332dd5",
    "kg2616-32-buildtree.tar.xz": "7cd6d32b1f7d1a090c6f248a0d01e5fc4624d20967da33bdab242e3c51886f39",  # noqa: E501 -- one name and its digest
    "kg2616-32-config": "9b5f0d0d69cb2381fcf029c70be65cb346a7411843cfaa2c69864b11577eee01",
    "kg2616-32-source.tar.xz": "1ecc3761554aebfd75ae837713df2ed231b9536555b828ea32b435cfcc258110",
    "kg2616-32.bzImage": "49f396cd94742274144a98af65dfe6bcc8a3e5143eadcf78ba9e3c00f66f01e1",
    "kg2616-64-buildtree.tar.xz": "f849db50adab8b505950c1a851afe2d6501cde797d1785a0fff80728ebbd1193",  # noqa: E501 -- one name and its digest
    "kg2616-64-config": "a619452c80898e2d027dbc2dc2e648f04ef1e8c766ba173c2b6f533f2edf3fcc",
    "kg2616-64-source.tar.xz": "54bbec71ed4028c63ffb55d7216be8cf2284773162aa5374cc77c27e646ead08",
    "kg2616-64.bzImage": "4305ee756596fed3d9c7d7fa266b04d3db4f74a94ca199d19d96b6d78288d86f",
    "kg2625-32-buildtree.tar.xz": "52c24084df572417fb5657ddc6f56594b9b884d79e8d1c6f4e550ac0f44a8273",  # noqa: E501 -- one name and its digest
    "kg2625-32-config": "c1b0d609c64c72f94e08716fc27c6c8641050697572e422f61de3ef512216b75",
    "kg2625-32-source.tar.xz": "09cce4da81028a67dfc63e133f724b18bebe98d8572eb17a8f7281b9a833c1a8",
    "kg2625-32.bzImage": "38b6af0b0e3f3f92cfe7210e3a914a9efbc3652ec3bd75770ae9941a3dd5dc98",
    "kg2625-64-buildtree.tar.xz": "6a64ef1ad4d87c028e776143be5a1393589ac289c867358ff7dd51925df7deef",  # noqa: E501 -- one name and its digest
    "kg2625-64-config": "0ded8cc46859e5faf8260b03d3f7aaac68dafe94dd342e9ecb8c4b94337bd19c",
    "kg2625-64-source.tar.xz": "c64efda384ff51687ab94c7961a65866690cc7730b92b988cb55328ea12db064",
    "kg2625-64.bzImage": "44bf1ebb1001571b78c3de15fe3072cda47bd2b7ab89975f00b83eeffa003e19",
    "kg2632-64-buildtree.tar.xz": "16cd8eabcaf5f2e67d0ac2cec3a3e33811499bd6ce5279526f2f16b134c94046",  # noqa: E501 -- one name and its digest
    "kg2632-64-config": "224010e14cc6670b7a41813019732126a014fe19cdef3cd87c35d1cd73601d52",
    "kg2632-64-source.tar.xz": "79d28a209b7246d5c52b1bb7b73ccb1529ed3b18ad449ade6f3df3f549a34c38",
    "kg2632-64.bzImage": "41a5d79e3e05a2f2b1ca78fc6ce30d20e3e247af6b648e7d41ac8c11494bc1e4",
    "userland-source-32.tar.xz": "02954b31f477a3752b9ae3d3ddfc088a628ebc24ea7e13e6712a7207777cc8b2",
    "userland-source-64.tar.xz": "d3ba14a373ccd5e19b440fbb31feddf85167f1665ba2ccb9ceca2a8704feb634",
}
"""What ``ci-assets-kmodcov-guests-1`` holds: the five 2.6 debug guests and the shared
userland. Written out, because a rebuilt guest's pins move to a later release."""


def all_published_pins() -> dict:
    """Return today's pins with the assets of every recipe guest added."""
    pins = kmodcov_guests._load_pins()
    assets = dict(pins["assets"])
    for gid in kmodcov_guests.guest_ids(kmodcov_guests.load_guest_recipe()):
        for suffix in kmodcov_guests.ASSET_SUFFIXES:
            assets.setdefault(f"{gid}{suffix}", _PLACEHOLDER)
    return {**pins, "assets": assets}


def five_published_pins() -> dict:
    """Return the pins as they were with one guests release: its assets, from literal data."""
    pins = kmodcov_guests._load_pins()
    kept = {k: v for k, v in pins.items() if k not in ("asset_release", "rebuild")}
    return {**kept, "release": "ci-assets-kmodcov-guests-1", "assets": dict(RELEASE_1_ASSETS)}


@pytest.fixture
def published_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every recipe guest read as published for the test's duration."""
    pins = all_published_pins()
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)


@pytest.fixture
def published_five(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make only the five 2.6 guests read as published for the test's duration."""
    pins = five_published_pins()
    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
