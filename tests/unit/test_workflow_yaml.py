"""The shared workflow parse (`tests/_fixtures/workflow_yaml.py`) reads as a fresh parse would.

One parse per text per session, and every caller gets its own copy: a test that
changes what it read cannot change what the next test reads, an edited file is
parsed again, and another session parses for itself.
"""

from pathlib import Path

import pytest
import yaml

from tests._fixtures import workflow_yaml

pytestmark = pytest.mark.interpreter_agnostic

_TEXT = "jobs:\n  build:\n    steps:\n      - run: make all\n"


def test_each_caller_gets_its_own_copy(tmp_path: Path) -> None:
    path = tmp_path / "ci.yml"
    path.write_text(_TEXT, encoding="utf-8")
    session = pytest.Stash()

    first = workflow_yaml.load(path, session)
    first["jobs"]["build"]["steps"].append({"run": "rm -rf /"})
    first["jobs"].clear()

    assert workflow_yaml.load(path, session) == yaml.safe_load(_TEXT)


def test_an_edited_file_is_parsed_again(tmp_path: Path) -> None:
    path = tmp_path / "ci.yml"
    path.write_text(_TEXT, encoding="utf-8")
    session = pytest.Stash()
    workflow_yaml.load(path, session)

    path.write_text(_TEXT.replace("make all", "make other"), encoding="utf-8")

    assert workflow_yaml.load(path, session)["jobs"]["build"]["steps"] == [{"run": "make other"}]


def test_a_session_parses_a_text_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "ci.yml"
    path.write_text(_TEXT, encoding="utf-8")
    parses: list[str] = []
    real = yaml.safe_load

    def counting(text: str) -> object:
        parses.append(text)
        return real(text)

    monkeypatch.setattr(workflow_yaml.yaml, "safe_load", counting)
    one, other = pytest.Stash(), pytest.Stash()
    for _ in range(3):
        workflow_yaml.load(path, one)
    workflow_yaml.load(path, other)
    workflow_yaml.load(path, None)  # at collection: parsed, nothing kept
    assert len(parses) == 3
