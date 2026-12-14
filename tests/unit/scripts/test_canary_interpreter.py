"""The next-Python canary climbs from its minor's first release candidate uv can download."""

import json

import pytest

from scripts import canary_interpreter as ci


def _listing(*versions: str, implementation: str = "cpython", variant: str = "default") -> str:
    """uv's ``python list --output-format json`` answer, one entry per version."""
    return json.dumps(
        [
            {
                "key": f"{implementation}-{v}-linux-x86_64-gnu",
                "version": v,
                "implementation": implementation,
                "variant": variant,
                "path": None,
            }
            for v in versions
        ]
    )


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ((), None),
        (("3.16.0a1",), None),
        (("3.16.0a1", "3.16.0b3"), None),
        (("3.16.0a7", "3.16.0b4", "3.16.0rc1"), "3.16.0rc1"),
        (("3.16.0rc2", "3.16.0"), "3.16.0"),
        (("3.16.0.dev0",), None),
        (("3.16.0", "3.16.1", "3.17.0a1"), "3.16.1"),
        (("3.15.2",), None),
    ],
    ids=["none", "alpha", "beta", "rc1", "rc-and-final", "dev", "newest-final", "other-minor"],
)
def test_only_a_candidate_or_final_of_the_minor_counts(
    versions: "tuple[str, ...]", expected: "str | None"
) -> None:
    assert ci.climbable_release(_listing(*versions), "3.16") == expected


def test_other_implementations_and_variants_do_not_count() -> None:
    assert ci.climbable_release(_listing("3.16.0", implementation="pypy"), "3.16") is None
    assert ci.climbable_release(_listing("3.16.0", variant="freethreaded"), "3.16") is None


def test_main_prints_the_release_or_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ci, "list_downloads", lambda _minor: _listing("3.16.0a1", "3.16.0b2"))
    assert ci.main(["3.16"]) == 0
    assert capsys.readouterr().out == ""
    monkeypatch.setattr(ci, "list_downloads", lambda _minor: _listing("3.16.0rc1"))
    assert ci.main(["3.16"]) == 0
    assert capsys.readouterr().out == "3.16.0rc1\n"
    monkeypatch.setattr(ci, "list_downloads", lambda _minor: _listing("3.16.0"))
    assert ci.main(["3.16"]) == 0
    assert capsys.readouterr().out == "3.16.0\n"


@pytest.mark.parametrize("argv", [[], ["3"], ["3.16", "extra"], ["3.16.0"]])
def test_main_takes_one_minor(argv: "list[str]", capsys: pytest.CaptureFixture[str]) -> None:
    assert ci.main(argv) == 2
    assert "MINOR" in capsys.readouterr().err
