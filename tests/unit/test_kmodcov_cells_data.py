"""The kmodcov guest cells take their word size, attribution and releases from their homes."""

import pytest

from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_matrix import guest_profiles, required_attribution
from tests.e2e.cov import _kmodcov_cells as cells
from tests.e2e.cov import _kmodcov_guests as guests


def test_cells_take_word_and_attribution_from_their_homes():
    assert cells.cell("kg2616-32/gcc47").word == 32
    assert cells.cell("kg2616-64/gcc47").needs_attribution is True
    assert cells.cell("kg2625-64/gcc47").needs_attribution is False


def test_releases_are_the_recipe_versions_of_the_published_guests():
    assert guests.RELEASES == {
        "kg2616-64": "2.6.16.62",
        "kg2616-32": "2.6.16.62",
        "kg2625-64": "2.6.25.20",
        "kg2625-32": "2.6.25.20",
        "kg2632-64": "2.6.32.71",
    }


_SYNTHETIC_RECIPE = {
    "kernels": {
        "kg2616-64": {"arch": "x86_64", "version": "2.6.16.62", "checks": ["a"]},
        "kg515-32": {
            "arch": "i386",
            "version": "5.15.227",
            "checks": ["b"],
            "variants": {"gcov": {"frags": [], "checks": []}},
        },
    }
}


@pytest.fixture
def synthetic(monkeypatch, request):
    """The recipe above, with *request.param* the pinned kernels."""
    pinned = request.param
    monkeypatch.setattr(kmodcov_guests, "load_guest_recipe", lambda: _SYNTHETIC_RECIPE)
    monkeypatch.setattr(
        kmodcov_guests, "_load_pins", lambda: {"assets": {f"{g}.bzImage": "0" * 64 for g in pinned}}
    )
    return pinned


@pytest.mark.parametrize("synthetic", [("kg2616-64",)], indirect=True)
def test_an_unpinned_recipe_entry_is_no_guest_column_or_cell(synthetic):
    assert kmodcov_guests.GUESTS == ("kg2616-64",)
    assert {p.guest for p in guest_profiles()} == {"kg2616-64"}
    for spec in ("kg515-32/gcc47", "kg515-32-gcov/gcc47"):
        with pytest.raises(ValueError, match="is not a kmodcov guest"):
            cells.cell(spec)
    assert required_attribution("kg515-32") is None


@pytest.mark.parametrize("synthetic", [("kg2616-64", "kg515-32", "kg515-32-gcov")], indirect=True)
def test_an_i386_variant_id_is_32_bit_everywhere(synthetic):
    assert kmodcov_guests.GUESTS == ("kg2616-64", "kg515-32", "kg515-32-gcov")
    words = {p.guest: p.word for p in guest_profiles()}
    assert words == {"kg2616-64": 64, "kg515-32": 32, "kg515-32-gcov": 32}
    assert cells.cell("kg515-32-gcov/gcc47").word == 32
    assert cells.cell("kg515-32-gcov/gcc47").needs_attribution is False
    assert cells.cell("kg2616-64/gcc47").needs_attribution is True
