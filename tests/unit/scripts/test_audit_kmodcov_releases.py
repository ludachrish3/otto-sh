"""scripts/audit_kmodcov_releases.py: every pinned file is asked of its release, and every one that
is not there as pinned is named.

GitHub is a stand-in: it answers what ``gh api`` prints for the releases of a small table.
"""

import json

import pytest

from scripts import audit_kmodcov_releases as audit
from tests._fixtures import kmodcov_guests

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

PINS = kmodcov_guests.pinned_releases()
INPUTS = kmodcov_guests.load_pins()["inputs_release"]
GUESTS = [release for release in PINS if release != INPUTS]


class GitHub:
    """What the releases hold: release to name to digest as GitHub states it (None: no digest)."""

    def __init__(self) -> None:
        self.held = {
            release: {name: f"sha256:{pin}" for name, pin in files.items()}
            for release, files in PINS.items()
        }
        self.asked: "list[str]" = []
        self.broken: "list[str]" = []
        """What GitHub says instead of an answer, one a call until the list is empty."""
        self.cut = 0
        """How many listings end in the middle of a row."""

    def api(self, endpoint: str, jq: "str | None" = None, *, paginate: bool = False) -> str:
        self.asked.append(endpoint)
        if self.broken:
            raise OSError(f"gh api {endpoint}: {self.broken.pop(0)}")
        ids = dict(enumerate(self.held))
        tag = endpoint.rpartition("/releases/tags/")[2]
        if "/releases/tags/" in endpoint:
            if tag not in self.held:
                raise OSError(f"gh api {endpoint}: HTTP 404: Not Found")
            return f"{next(i for i, name in ids.items() if name == tag)}\n"
        assert paginate, "a release holds more files than one page lists"
        assert jq is not None
        release = ids[int(endpoint.split("/releases/")[1].split("/", maxsplit=1)[0])]
        rows = [json.dumps({"name": n, "digest": d}) for n, d in self.held[release].items()]
        if self.cut:
            self.cut -= 1
            return "\n".join(rows)[:-5]
        return "\n".join(rows) + "\n"


@pytest.fixture
def github(monkeypatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(audit, "gh_api", fake.api)
    fake.pauses = []
    monkeypatch.setattr(kmodcov_guests.time, "sleep", fake.pauses.append)
    return fake


def test_releases_that_hold_every_pinned_file_are_green_and_each_was_asked(github, capsys):
    assert audit.main() == 0
    tags = [e.rpartition("/")[2] for e in github.asked if "/releases/tags/" in e]
    assert sorted(tags) == sorted(PINS)
    assert len(GUESTS) == 3, "premise: more than one guests release is named by the pins"
    said = capsys.readouterr().out
    for release, files in PINS.items():
        assert f"{release}: {len(files)} pinned files" in said


def test_every_missing_or_different_file_is_named_not_only_the_first(github, capsys):
    gone, also_gone = list(PINS[INPUTS])[:2]
    changed = next(iter(PINS[GUESTS[0]]))
    unsaid = next(iter(PINS[GUESTS[1]]))
    del github.held[INPUTS][gone]
    del github.held[INPUTS][also_gone]
    github.held[GUESTS[0]][changed] = f"sha256:{'e' * 64}"
    github.held[GUESTS[1]][unsaid] = None
    assert audit.main() == 1
    lines = capsys.readouterr().err.splitlines()
    for name in (gone, also_gone):
        assert f"{INPUTS}: {name} is missing (pinned sha256 {PINS[INPUTS][name]})" in lines
    pin = PINS[GUESTS[0]][changed]
    assert f"{GUESTS[0]}: {changed} has sha256 {'e' * 64}, pinned {pin}" in lines
    assert (
        f"{GUESTS[1]}: {unsaid} has no digest from GitHub (pinned sha256 {PINS[GUESTS[1]][unsaid]})"
    ) in lines
    assert len([line for line in lines if line.startswith("ci-assets-")]) == 4


def test_a_release_that_cannot_be_read_is_named_and_the_others_are_still_judged(github, capsys):
    del github.held[INPUTS]
    changed = next(iter(PINS[GUESTS[0]]))
    del github.held[GUESTS[0]][changed]
    assert audit.main() == 1
    said = capsys.readouterr().err
    assert f"{INPUTS}: cannot be read: " in said
    assert "404" in said
    assert f"{GUESTS[0]}: {changed} is missing" in said


@pytest.mark.parametrize("said", ["HTTP 502: Bad Gateway", "timed out", "unexpected EOF"])
def test_a_call_that_fails_is_made_again_before_a_release_is_called_unreadable(github, said):
    github.broken = [said, said]
    assert audit.main() == 0
    assert github.pauses == list(kmodcov_guests.PAUSES_S)
    assert github.asked[0] == github.asked[1] == github.asked[2]


def test_a_listing_that_is_cut_off_is_asked_for_again(github):
    github.cut = 1
    assert audit.main() == 0
    assert github.pauses == [kmodcov_guests.PAUSES_S[0]]


def test_a_release_that_is_not_there_is_asked_for_once(github):
    del github.held[INPUTS]
    assert audit.main() == 1
    assert github.pauses == []


def test_a_github_that_stays_broken_is_red_and_says_what_it_said(github, capsys):
    github.broken = ["HTTP 503: down"] * 99
    assert audit.main() == 1
    told = capsys.readouterr().err
    for release in PINS:
        assert f"{release}: cannot be read: " in told
    assert "HTTP 503: down" in told


def test_a_file_no_pin_names_is_no_problem(github):
    github.held[INPUTS]["later.txt"] = f"sha256:{'a' * 64}"
    assert audit.main() == 0
