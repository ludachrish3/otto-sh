"""Pin files for the two publication states the guest projections are checked in.

``published_all`` makes every guest of the build recipe read as published: it lays
placeholder assets of any recipe guest the pins do not name over the real pins, so
a recipe guest added before its release still shows what each projection of the
guest-tree inventory becomes once it is published. ``published_five`` is the state
before the newer guests' release: only the pin file's own ``release`` (the five 2.6
guests and the shared userland), every asset another release holds left out. Neither
touches ``kmodcov_guest_pins.json``, and nothing is fetched.
"""

import pytest

from tests._fixtures import kmodcov_guests

ASSET_SUFFIXES = ("-buildtree.tar.xz", "-config", "-source.tar.xz", ".bzImage")
"""The assets one guest's build publishes, each named ``<guest><suffix>``."""

_PLACEHOLDER = "0" * 64


def all_published_pins() -> dict:
    """Return today's pins with the assets of every recipe guest added."""
    pins = kmodcov_guests._load_pins()
    assets = dict(pins["assets"])
    for gid in kmodcov_guests.guest_ids(kmodcov_guests.load_guest_recipe()):
        for suffix in ASSET_SUFFIXES:
            assets.setdefault(f"{gid}{suffix}", _PLACEHOLDER)
    return {**pins, "assets": assets}


def five_published_pins() -> dict:
    """Return today's pins without the assets of any later release: the five 2.6 guests."""
    pins = kmodcov_guests._load_pins()
    later = pins.get("asset_release", {})
    assets = {name: sha for name, sha in pins["assets"].items() if name not in later}
    return {**{k: v for k, v in pins.items() if k != "asset_release"}, "assets": assets}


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
