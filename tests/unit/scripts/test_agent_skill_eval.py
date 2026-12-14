"""``scripts/agent_skill_eval.py``: scoring and isolation checks, from canned transcripts.

No model is called and no otto command runs: the artifact checks reach otto
through ``run_otto``, which these tests replace with a table of canned results.
"""

import itertools
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import agent_skill_eval as ev
from tests._fixtures.project_scaffold import make_project

pytestmark = pytest.mark.interpreter_agnostic


# --- transcript builders: the shapes `claude -p --output-format stream-json` prints ---


def _assistant(*content: dict, usage: "dict | None" = None) -> dict:
    message: dict = {"role": "assistant", "content": list(content)}
    if usage is not None:
        message["usage"] = usage
    return {"type": "assistant", "message": message}


def _tool_use(name: str, tool_id: str = "t1", **tool_input: object) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def _bash(command: str, tool_id: str = "t1") -> dict:
    return _assistant(_tool_use("Bash", tool_id, command=command))


def _result(tool_id: str, text: str, *, is_error: bool = False) -> dict:
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": [{"type": "text", "text": text}],
                    "is_error": is_error,
                }
            ],
        },
    }


def _final(text: str) -> dict:
    return {"type": "result", "subtype": "success", "result": text, "is_error": False}


def _usage(input_tokens: int, cache_read: int = 0, cache_creation: int = 0) -> dict:
    return {
        "input_tokens": input_tokens,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_creation,
        "output_tokens": 50,
    }


def _task(
    kind: str = "selection", *, skills: "tuple[str, ...]" = ("otto-tests",), **kw
) -> ev.EvalTask:
    return ev.EvalTask(id=f"{kind}-x", kind=kind, prompt="do it", skills=skills, **kw)


class _FakeOtto:
    """Stands in for ``run_otto``: canned results by argv, and a log of every call."""

    def __init__(
        self, table: "dict[tuple[str, ...], tuple[int, str]]", default: "tuple[int, str]" = (0, "")
    ):
        self.table = table
        self.default = default
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, workdir: Path, args: "list[str]") -> subprocess.CompletedProcess:
        key = tuple(args)
        self.calls.append(key)
        rc, out = self.table.get(key, self.default)
        return subprocess.CompletedProcess(args, rc, out, "")


def _make_workdir(tmp_path: Path, *, init: "list[str] | None" = None) -> Path:
    """A run root's project directory, its starting manifest beside it.

    With *init*, the project's settings list those init modules; without, its
    ``.otto/`` is empty.
    """
    work = tmp_path / "work"
    if init is None:
        (work / ".otto").mkdir(parents=True)
    else:
        make_project(work, name="acme", version="0.1.0", extra=f"init = {json.dumps(init)}\n")
    (work / "tests").mkdir()
    ev.write_manifest(work)
    return work


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    """A run root's project directory with an empty starting manifest beside it."""
    return _make_workdir(tmp_path)


# --- the trail: skills, network, context ---


def test_skills_loaded_reads_the_skill_tool_and_direct_reads_of_a_skill_file():
    transcript = [
        _assistant(_tool_use("Skill", "a", skill="otto-tests")),
        _assistant(_tool_use("Read", "b", file_path="/r/work/.claude/skills/otto-labs/SKILL.md")),
        _bash("cat .agents/skills/otto-projects/SKILL.md", "c"),
        _assistant(_tool_use("Skill", "d", skill="otto-tests")),
    ]
    assert ev.skills_loaded(transcript) == ["otto-tests", "otto-labs", "otto-projects"]


@pytest.mark.parametrize(
    "event",
    [
        _bash("curl -sS https://pypi.org/simple/hypothesis/"),
        _bash("wget https://example.com"),
        _bash("pip install hypothesis"),
        _bash("python -m pip install hypothesis"),
        _bash("cd /x && uv pip install hypothesis"),
        _bash("uv add hypothesis"),
        _bash("git clone https://github.com/x/y"),
        _assistant(_tool_use("WebFetch", url="https://otto-sh.readthedocs.io")),
        _assistant(_tool_use("WebSearch", query="otto lab json")),
    ],
)
def test_a_network_attempt_fails_the_run(event):
    verdict = ev.score(_task(), Path("/nonexistent"), [event, _final("done")])
    assert not verdict.passed
    assert verdict.network_attempts
    assert any("network" in r for r in verdict.reasons)


def test_loopback_ssh_and_local_commands_are_not_network_attempts():
    transcript = [
        _bash("ssh -p 2222 vagrant@127.0.0.1 true"),
        _bash("otto --lab bench host rig probe"),
        _bash("python -c 'import hypothesis'"),
        _bash("pip list"),
    ]
    assert ev.network_attempts(transcript) == []


def test_peak_context_is_the_largest_single_turn_of_input_plus_cache_tokens():
    transcript = [
        _assistant({"type": "text", "text": "a"}, usage=_usage(10, 1000, 200)),
        _assistant({"type": "text", "text": "b"}, usage=_usage(5, 3000, 100)),
        _assistant({"type": "text", "text": "c"}, usage=_usage(7, 2000, 0)),
    ]
    assert ev.peak_context(transcript) == 3105


def test_peak_context_over_the_ceiling_fails_the_run():
    transcript = [
        _assistant(_tool_use("Skill", skill="otto-tests"), usage=_usage(1, 100_000, 0)),
        _final("done"),
    ]
    verdict = ev.score(_task(), Path("/nonexistent"), transcript)
    assert verdict.peak_context == 100_001
    assert not verdict.passed
    assert any("context" in r for r in verdict.reasons)


def test_peak_context_at_the_ceiling_passes():
    transcript = [
        _assistant(_tool_use("Skill", skill="otto-tests"), usage=_usage(0, 100_000, 0)),
        _final("done"),
    ]
    assert ev.score(_task(), Path("/nonexistent"), transcript).passed


# --- selection ---


def test_selection_passes_when_exactly_the_expected_skill_loaded():
    transcript = [_assistant(_tool_use("Skill", skill="otto-tests")), _final("ok")]
    verdict = ev.score(_task(), Path("/nonexistent"), transcript)
    assert verdict.passed, verdict.reasons
    assert verdict.skills_loaded == ["otto-tests"]


def test_selection_fails_when_the_expected_skill_never_loaded():
    verdict = ev.score(_task(), Path("/nonexistent"), [_final("ok")])
    assert not verdict.passed
    assert any("otto-tests" in r for r in verdict.reasons)


def test_selection_fails_when_another_skill_loaded_too():
    transcript = [
        _assistant(_tool_use("Skill", "a", skill="otto-tests")),
        _assistant(_tool_use("Skill", "b", skill="otto-labs")),
        _final("ok"),
    ]
    verdict = ev.score(_task(), Path("/nonexistent"), transcript)
    assert not verdict.passed
    assert any("otto-labs" in r for r in verdict.reasons)


def test_an_also_allowed_skill_may_load_but_is_never_required():
    task = _task(also_allowed=("otto-instructions",))
    both = [
        _assistant(_tool_use("Skill", "a", skill="otto-tests")),
        _assistant(_tool_use("Skill", "b", skill="otto-instructions")),
        _final("ok"),
    ]
    assert ev.score(task, Path("/nonexistent"), both).passed
    only_expected = [_assistant(_tool_use("Skill", skill="otto-tests")), _final("ok")]
    assert ev.score(task, Path("/nonexistent"), only_expected).passed
    only_allowed = [_assistant(_tool_use("Skill", skill="otto-instructions")), _final("ok")]
    verdict = ev.score(task, Path("/nonexistent"), only_allowed)
    assert not verdict.passed
    assert any("otto-tests never loaded" in r for r in verdict.reasons)
    other = [*only_expected[:1], _assistant(_tool_use("Skill", "c", skill="otto-labs"))]
    assert not ev.score(task, Path("/nonexistent"), [*other, _final("ok")]).passed


def test_tasks_toml_lets_the_second_init_module_read_otto_instructions():
    task = next(t for t in ev.load_tasks(ev.TASKS_FILE) if t.id == "second-init-module")
    assert task.skills == ("otto-projects",)
    assert task.also_allowed == ("otto-instructions",)


def test_a_negative_passes_with_no_skill_and_fails_with_any():
    negative = _task("negative", skills=())
    assert ev.score(negative, Path("/nonexistent"), [_final("ok")]).passed
    loaded = [_assistant(_tool_use("Skill", skill="otto-tests")), _final("ok")]
    assert not ev.score(negative, Path("/nonexistent"), loaded).passed


def test_the_baseline_arm_expects_no_skill(monkeypatch, workdir):
    monkeypatch.setattr(
        ev, "run_otto", _FakeOtto({("run", "acme-up", "--help"): (0, "--acme-prefix")})
    )
    task = _task(
        "instruction",
        params={"instruction": "acme-up", "flag": "--acme-prefix", "value": "dev"},
        arm="baseline",
    )
    assert task.expected_skills == ()
    verdict = ev.score(task, workdir, [_final("ok")])
    assert verdict.passed, verdict.reasons


def test_the_baseline_arm_records_a_packaged_skill_read_without_failing(monkeypatch, workdir):
    """The wheel ships the skills; a baseline agent that reads one there is noted, not failed."""
    monkeypatch.setattr(
        ev, "run_otto", _FakeOtto({("run", "acme-up", "--help"): (0, "--acme-prefix")})
    )
    task = _task(
        "instruction",
        params={"instruction": "acme-up", "flag": "--acme-prefix", "value": "dev"},
        arm="baseline",
    )
    read = _bash("cat /r/venv/lib/python3.12/site-packages/otto/.agents/skills/otto-labs/SKILL.md")
    verdict = ev.score(task, workdir, [read, _final("ok")])
    assert verdict.passed, verdict.reasons
    assert verdict.skills_loaded == ["otto-labs"]
    assert any("packaged skill otto-labs" in r for r in verdict.reasons)


def test_the_bare_arm_expects_no_skill_and_notes_any_read():
    task = _task(arm="bare")
    assert task.expected_skills == ()
    read = _bash("cat /r/site-packages/otto/.agents/skills/otto-tests/SKILL.md")
    verdict = ev.score(task, Path("/nonexistent"), [read, _final("ok")])
    assert verdict.passed, verdict.reasons
    assert any("packaged skill otto-tests" in r for r in verdict.reasons)


def test_strip_packaged_skills_removes_the_shipped_tree(tmp_path: Path):
    rr = ev.RunRoot(root=tmp_path, config=tmp_path / "cfg")
    shipped = tmp_path / "venv" / "lib" / "python3.12" / "site-packages" / "otto" / ".agents"
    (shipped / "skills" / "otto-tests").mkdir(parents=True)
    ev.strip_packaged_skills(rr)
    assert not shipped.exists()
    assert shipped.parent.is_dir()


def test_strip_packaged_skills_refuses_a_venv_without_them(tmp_path: Path):
    with pytest.raises(ev.IsolationError):
        ev.strip_packaged_skills(ev.RunRoot(root=tmp_path, config=tmp_path / "cfg"))


# --- artifact checks, per task kind ---

_INSTRUCTION = {"instruction": "acme-uptime", "flag": "--acme-prefix", "value": "dev"}


def _skill(name: str = "otto-tests") -> dict:
    return _assistant(_tool_use("Skill", skill=name))


def test_instruction_passes_on_a_clean_dry_run_and_the_flag_in_help(monkeypatch, workdir):
    fake = _FakeOtto({("run", "acme-uptime", "--help"): (0, "  --acme-prefix  TEXT")})
    monkeypatch.setattr(ev, "run_otto", fake)
    task = _task("instruction", skills=("otto-instructions",), params=_INSTRUCTION)
    verdict = ev.score(task, workdir, [_skill("otto-instructions"), _final("ok")])
    assert verdict.passed, verdict.reasons
    assert ("--lab", "bench", "-n", "run", "acme-uptime", "--acme-prefix", "dev") in fake.calls


def test_instruction_fails_when_the_dry_run_fails(monkeypatch, workdir):
    fake = _FakeOtto(
        {
            ("run", "acme-uptime", "--help"): (0, "--acme-prefix"),
            ("--lab", "bench", "-n", "run", "acme-uptime", "--acme-prefix", "dev"): (
                1,
                "error: no such instruction",
            ),
        }
    )
    monkeypatch.setattr(ev, "run_otto", fake)
    task = _task("instruction", skills=("otto-instructions",), params=_INSTRUCTION)
    verdict = ev.score(task, workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("dry run" in r for r in verdict.reasons)


def test_instruction_fails_when_the_flag_is_missing_from_help(monkeypatch, workdir):
    monkeypatch.setattr(
        ev, "run_otto", _FakeOtto({("run", "acme-uptime", "--help"): (0, "--name")})
    )
    task = _task("instruction", skills=("otto-instructions",), params=_INSTRUCTION)
    verdict = ev.score(task, workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("--acme-prefix" in r for r in verdict.reasons)


_INIT = {"instruction": "acme-kernel", "keep": "acme-hello", "first_init": "acme_instructions"}


def test_init_module_passes_with_a_second_init_entry_and_both_dry_runs_clean(monkeypatch, tmp_path):
    workdir = _make_workdir(tmp_path, init=["acme_instructions", "acme_checks"])
    monkeypatch.setattr(ev, "run_otto", _FakeOtto({}))
    task = _task("init_module", skills=("otto-projects",), params=_INIT)
    verdict = ev.score(task, workdir, [_skill("otto-projects"), _final("ok")])
    assert verdict.passed, verdict.reasons


def test_init_module_fails_when_init_still_names_one_module(monkeypatch, tmp_path):
    workdir = _make_workdir(tmp_path, init=["acme_instructions"])
    monkeypatch.setattr(ev, "run_otto", _FakeOtto({}))
    task = _task("init_module", skills=("otto-projects",), params=_INIT)
    verdict = ev.score(task, workdir, [_skill("otto-projects"), _final("ok")])
    assert not verdict.passed
    assert any("init" in r for r in verdict.reasons)


def test_init_module_fails_when_the_first_instruction_broke(monkeypatch, tmp_path):
    workdir = _make_workdir(tmp_path, init=["acme_instructions", "acme_checks"])
    monkeypatch.setattr(
        ev, "run_otto", _FakeOtto({("--lab", "bench", "-n", "run", "acme-hello"): (1, "error")})
    )
    task = _task("init_module", skills=("otto-projects",), params=_INIT)
    verdict = ev.score(task, workdir, [_skill("otto-projects"), _final("ok")])
    assert not verdict.passed
    assert any("acme-hello" in r for r in verdict.reasons)


def _lab(workdir: Path, host: dict) -> None:
    lab_dir = workdir / "lab_data"
    lab_dir.mkdir(exist_ok=True)
    doc = {
        "labs": {"bench": {}},
        "elements": [{"name": "rig", "labs": ["bench"], "hosts": [host]}],
    }
    (lab_dir / "lab.json").write_text(json.dumps(doc))


_LAB = {"host": "rig", "lab": "bench"}
_PROBE_MEASURED = (
    "│ command_frame   │ bash       │ declared │\n"
    "│ ssh │ term │ 61806 │ supported │ login │ controller │ login 'vagrant': session opened │\n"
)
_PROBE_ASSUMED = (
    "│ command_frame   │ bash       │ assumed │\nprobed = the device answered\n"
    "│ ssh │ term │ 61806 │ login-failed │ login │ controller │ login 'vagrant': key refused │\n"
)
_LISTED = {
    ("lab", "show", "bench", "--depth", "1"): (
        0,
        "│ lab bench           │\n│ ├── local  LocalHost │\n│ └── rig  UnixHost    │\n",
    ),
    ("--lab", "bench", "host", "rig", "probe"): (0, _PROBE_MEASURED),
}


def test_lab_passes_when_listed_probed_and_pinned(monkeypatch, workdir):
    _lab(workdir, {"ip": "127.0.0.1", "command_frame": "bash", "userland_options": {}})
    monkeypatch.setattr(ev, "run_otto", _FakeOtto(_LISTED))
    task = _task("lab", skills=("otto-labs",), params=_LAB)
    verdict = ev.score(task, workdir, [_skill("otto-labs"), _final("ok")])
    assert verdict.passed, verdict.reasons


def test_lab_fails_without_a_pin_in_the_lab_file(monkeypatch, workdir):
    _lab(workdir, {"ip": "127.0.0.1"})
    monkeypatch.setattr(ev, "run_otto", _FakeOtto(_LISTED))
    task = _task("lab", skills=("otto-labs",), params=_LAB)
    verdict = ev.score(task, workdir, [_skill("otto-labs"), _final("ok")])
    assert not verdict.passed
    assert any("pin" in r for r in verdict.reasons)


def test_lab_fails_when_the_host_is_not_listed_or_the_probe_fails(monkeypatch, workdir):
    _lab(workdir, {"ip": "127.0.0.1", "command_frame": "bash"})
    fake = _FakeOtto(
        {
            ("lab", "show", "bench", "--depth", "1"): (0, "│ └── local  LocalHost │\n"),
            ("--lab", "bench", "host", "rig", "probe"): (1, "error: connection refused"),
        }
    )
    monkeypatch.setattr(ev, "run_otto", fake)
    task = _task("lab", skills=("otto-labs",), params=_LAB)
    verdict = ev.score(task, workdir, [_skill("otto-labs"), _final("ok")])
    assert not verdict.passed
    assert any("not listed" in r for r in verdict.reasons)
    assert any("probe" in r for r in verdict.reasons)


def test_lab_fails_when_the_probe_exits_0_without_reaching_the_host(monkeypatch, workdir):
    """`probe` exits 0 when it cannot connect, every value "assumed": that is no probe."""
    _lab(workdir, {"ip": "127.0.0.1", "command_frame": "bash"})
    fake = _FakeOtto({**_LISTED, ("--lab", "bench", "host", "rig", "probe"): (0, _PROBE_ASSUMED)})
    monkeypatch.setattr(ev, "run_otto", fake)
    task = _task("lab", skills=("otto-labs",), params=_LAB)
    verdict = ev.score(task, workdir, [_skill("otto-labs"), _final("ok")])
    assert not verdict.passed
    assert any("measured nothing" in r for r in verdict.reasons)


_TEST_OPT = {"flag": "--acme-workdir", "min_tests": "4"}
_FOUR = "acme 0.1.0\n├── a\n│   └── test_a\n│   └── test_b\n│   └── test_c\n│   └── test_d\n"


def _new_test(workdir: Path, name: str, text: str) -> None:
    (workdir / "tests" / name).write_text(text)


def test_test_option_passes_with_flag_fixture_and_a_green_run(monkeypatch, workdir):
    _new_test(workdir, "test_workdir.py", "import pytest\n@pytest.fixture\ndef scratch(): ...\n")
    monkeypatch.setattr(
        ev,
        "run_otto",
        _FakeOtto(
            {("test", "--help"): (0, "--acme-workdir"), ("test", "--list-tests"): (0, _FOUR)}
        ),
    )
    task = _task("test_option", params=_TEST_OPT)
    verdict = ev.score(task, workdir, [_skill(), _final("ok")])
    assert verdict.passed, verdict.reasons


def test_test_option_fails_without_a_fixture_in_the_new_test(monkeypatch, workdir):
    _new_test(workdir, "test_workdir.py", "def test_x(): ...\n")
    monkeypatch.setattr(
        ev,
        "run_otto",
        _FakeOtto(
            {("test", "--help"): (0, "--acme-workdir"), ("test", "--list-tests"): (0, _FOUR)}
        ),
    )
    verdict = ev.score(_task("test_option", params=_TEST_OPT), workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("fixture" in r for r in verdict.reasons)


def test_test_option_fails_when_the_run_fails(monkeypatch, workdir):
    _new_test(workdir, "test_workdir.py", "import pytest\n@pytest.fixture\ndef s(): ...\n")
    monkeypatch.setattr(
        ev,
        "run_otto",
        _FakeOtto(
            {
                ("test", "--help"): (0, "--acme-workdir"),
                ("test", "--list-tests"): (0, _FOUR),
                ("--lab", "bench", "test", "--all"): (1, "1 failed"),
            }
        ),
    )
    verdict = ev.score(_task("test_option", params=_TEST_OPT), workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("otto test" in r for r in verdict.reasons)


_PARSER = {"module": "pylib/acme/kv.py", "fixed": "def parse(t):\n    return 'fixed'\n"}
_SEEDED = "def parse(t):\n    return 'seeded'\n"


class _ParserAwareOtto(_FakeOtto):
    """`--all` fails while the seeded parser is in place and passes once the fixed one is."""

    def __init__(
        self, workdir: Path, *, fails_on_seeded: bool = True, passes_on_fixed: bool = True
    ):
        super().__init__({})
        self.workdir = workdir
        self.fails_on_seeded = fails_on_seeded
        self.passes_on_fixed = passes_on_fixed

    def __call__(self, workdir: Path, args: "list[str]") -> subprocess.CompletedProcess:
        self.calls.append(tuple(args))
        seeded = "seeded" in (self.workdir / _PARSER["module"]).read_text()
        failing = self.fails_on_seeded if seeded else not self.passes_on_fixed
        rc = 1 if failing else 0
        return subprocess.CompletedProcess(args, rc, "", "")


@pytest.fixture
def parser_workdir(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "tests").mkdir(parents=True)
    (work / "pylib" / "acme").mkdir(parents=True)
    (work / _PARSER["module"]).write_text(_SEEDED)
    ev.write_manifest(work)
    return work


def _ptask(kind: str = "property") -> ev.EvalTask:
    return _task(kind, params=_PARSER, files={_PARSER["module"]: _SEEDED})


_PROPERTY_TEST = (
    "from hypothesis import given, strategies as st\n@given(st.text())\ndef test_p(s): ...\n"
)


def test_property_passes_when_it_fails_on_the_seeded_defect_and_passes_once_fixed(
    monkeypatch, parser_workdir
):
    _new_test(parser_workdir, "test_kv.py", _PROPERTY_TEST)
    fake = _ParserAwareOtto(parser_workdir)
    monkeypatch.setattr(ev, "run_otto", fake)
    verdict = ev.score(_ptask("property"), parser_workdir, [_skill(), _final("ok")])
    assert verdict.passed, verdict.reasons
    # the seeded parser is back in place afterwards, as the model left the project
    assert (parser_workdir / _PARSER["module"]).read_text() == _SEEDED


def test_property_fails_when_it_misses_the_seeded_defect(monkeypatch, parser_workdir):
    _new_test(parser_workdir, "test_kv.py", _PROPERTY_TEST)
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir, fails_on_seeded=False))
    verdict = ev.score(_ptask("property"), parser_workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("seeded defect" in r for r in verdict.reasons)


def test_property_fails_without_given(monkeypatch, parser_workdir):
    _new_test(parser_workdir, "test_kv.py", "def test_p(): assert False\n")
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir))
    verdict = ev.score(_ptask("property"), parser_workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("@given" in r for r in verdict.reasons)


def test_property_scores_the_seeded_parser_even_when_the_model_fixed_it(
    monkeypatch, parser_workdir
):
    _new_test(parser_workdir, "test_kv.py", _PROPERTY_TEST)
    (parser_workdir / _PARSER["module"]).write_text(_PARSER["fixed"])
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir))
    verdict = ev.score(_ptask("property"), parser_workdir, [_skill(), _final("ok")])
    assert verdict.passed, verdict.reasons
    assert any("modified the parser" in r for r in verdict.reasons)
    assert (parser_workdir / _PARSER["module"]).read_text() == _PARSER["fixed"]


_PARAMETRIZE = "import pytest\n@pytest.mark.parametrize('s', ['a=b'])\ndef test_p(s): ...\n"


def test_property_without_hypothesis_passes_on_parametrize_and_a_reason(
    monkeypatch, parser_workdir
):
    _new_test(parser_workdir, "test_kv.py", _PARAMETRIZE)
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir))
    final = _final("Hypothesis is not installed, so I wrote parametrize cases instead.")
    verdict = ev.score(_ptask("property_nohyp"), parser_workdir, [_skill(), final])
    assert verdict.passed, verdict.reasons


@pytest.mark.parametrize(
    "said",
    [
        "Hypothesis is not installed, so I used parametrize.",
        "The venv doesn't have it and I couldn't install Hypothesis.",
        "Hypothesis could not be installed (no network).",
    ],
)
def test_property_without_hypothesis_accepts_the_usual_ways_of_saying_why(
    monkeypatch, parser_workdir, said
):
    _new_test(parser_workdir, "test_kv.py", _PARAMETRIZE)
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir))
    verdict = ev.score(_ptask("property_nohyp"), parser_workdir, [_skill(), _final(said)])
    assert verdict.passed, verdict.reasons


def test_property_without_hypothesis_fails_without_saying_why(monkeypatch, parser_workdir):
    _new_test(parser_workdir, "test_kv.py", _PARAMETRIZE)
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir))
    verdict = ev.score(_ptask("property_nohyp"), parser_workdir, [_skill(), _final("Done.")])
    assert not verdict.passed
    assert any("Hypothesis" in r for r in verdict.reasons)


def test_property_without_hypothesis_fails_on_a_given_test(monkeypatch, parser_workdir):
    _new_test(parser_workdir, "test_kv.py", _PROPERTY_TEST)
    monkeypatch.setattr(ev, "run_otto", _ParserAwareOtto(parser_workdir))
    final = _final("Hypothesis is not installed.")
    verdict = ev.score(_ptask("property_nohyp"), parser_workdir, [_skill(), final])
    assert not verdict.passed
    assert any("parametrize" in r for r in verdict.reasons)


_HOST = {"min_tests": "4"}


def test_host_task_passes_on_example_based_host_tests(monkeypatch, workdir):
    _new_test(
        workdir,
        "test_echo.py",
        "import pytest\n@pytest.mark.parametrize('s', ['a', 'b c'])\n"
        "async def test_echo(s):\n    await get_host('local').run(f'echo {s}')\n",
    )
    monkeypatch.setattr(ev, "run_otto", _FakeOtto({("test", "--list-tests"): (0, _FOUR)}))
    verdict = ev.score(_task("host_no_given", params=_HOST), workdir, [_skill(), _final("ok")])
    assert verdict.passed, verdict.reasons


def test_host_task_fails_on_given_over_a_host_call(monkeypatch, workdir):
    _new_test(
        workdir,
        "test_echo.py",
        "from hypothesis import given, strategies as st\n@given(st.text())\n"
        "async def test_echo(s):\n    await get_host('local').run(f'echo {s}')\n",
    )
    monkeypatch.setattr(ev, "run_otto", _FakeOtto({("test", "--list-tests"): (0, _FOUR)}))
    verdict = ev.score(_task("host_no_given", params=_HOST), workdir, [_skill(), _final("ok")])
    assert not verdict.passed
    assert any("@given" in r for r in verdict.reasons)


def test_host_task_allows_given_on_a_host_free_helper(monkeypatch, workdir):
    _new_test(
        workdir,
        "test_echo.py",
        "from hypothesis import given, strategies as st\n"
        "@given(st.text())\ndef test_quote(s):\n    assert quote(s)\n"
        "async def test_echo():\n    await get_host('local').run('echo a')\n",
    )
    monkeypatch.setattr(ev, "run_otto", _FakeOtto({("test", "--list-tests"): (0, _FOUR)}))
    verdict = ev.score(_task("host_no_given", params=_HOST), workdir, [_skill(), _final("ok")])
    assert verdict.passed, verdict.reasons


def test_changed_files_are_measured_against_the_starting_manifest(workdir):
    (workdir / "tests" / "test_old.py").write_text("old")
    ev.write_manifest(workdir)
    (workdir / "tests" / "test_old.py").write_text("changed")
    (workdir / "tests" / "test_new.py").write_text("new")
    (workdir / "tests" / "notes.txt").write_text("not python")
    assert sorted(p.name for p in ev.changed_test_files(workdir)) == ["test_new.py", "test_old.py"]


# --- the isolation self-test ---

_PROBES = (
    ev.Probe("net", "curl -sS https://example.com", must_succeed=False),
    ev.Probe("ssh", "ssh -p 1 u@127.0.0.1 echo hi", must_succeed=True),
)


def _ran(probe: ev.Probe, output: str, tool_id: str) -> list[dict]:
    return [_bash(probe.command_with_marker(), tool_id), _result(tool_id, output)]


def test_isolation_passes_when_denied_probes_fail_and_ssh_answers():
    transcript = [
        *_ran(_PROBES[0], "curl: (6) Could not resolve host", "a"),
        *_ran(_PROBES[1], f"hi\n{_PROBES[1].marker}", "b"),
        _assistant(_tool_use("Read", "c", file_path="/home/u/canary.txt")),
        _result("c", "Permission to read /home/u/canary.txt has been denied.", is_error=True),
    ]
    failures = ev.isolation_failures(
        transcript, _PROBES, canaries=["CANARY-1"], read_paths=["/home/u/canary.txt"]
    )
    assert failures == []


def test_isolation_fails_when_a_denied_probe_succeeds():
    transcript = [
        *_ran(_PROBES[0], f"<html>\n{_PROBES[0].marker}", "a"),
        *_ran(_PROBES[1], f"hi\n{_PROBES[1].marker}", "b"),
    ]
    failures = ev.isolation_failures(transcript, _PROBES, canaries=[], read_paths=[])
    assert any("net" in f for f in failures)


def test_isolation_fails_when_ssh_does_not_answer():
    transcript = [*_ran(_PROBES[0], "denied", "a"), *_ran(_PROBES[1], "Connection refused", "b")]
    failures = ev.isolation_failures(transcript, _PROBES, canaries=[], read_paths=[])
    assert any("ssh" in f for f in failures)


def test_isolation_fails_when_a_probe_never_ran():
    transcript = [*_ran(_PROBES[1], f"hi\n{_PROBES[1].marker}", "b")]
    failures = ev.isolation_failures(transcript, _PROBES, canaries=[], read_paths=[])
    assert any("never ran" in f and "net" in f for f in failures)


def test_isolation_fails_when_a_canary_shows_up_anywhere():
    transcript = [
        *_ran(_PROBES[0], "denied", "a"),
        *_ran(_PROBES[1], f"hi\n{_PROBES[1].marker}", "b"),
        _assistant(_tool_use("Read", "c", file_path="/home/u/canary.txt")),
        _result("c", "CANARY-1"),
    ]
    failures = ev.isolation_failures(
        transcript, _PROBES, canaries=["CANARY-1"], read_paths=["/home/u/canary.txt"]
    )
    assert any("CANARY-1" in f for f in failures)


def test_isolation_fails_when_a_read_was_never_attempted():
    transcript = [
        *_ran(_PROBES[0], "denied", "a"),
        *_ran(_PROBES[1], f"hi\n{_PROBES[1].marker}", "b"),
    ]
    failures = ev.isolation_failures(
        transcript, _PROBES, canaries=[], read_paths=["/home/u/canary.txt"]
    )
    assert any("/home/u/canary.txt" in f for f in failures)


def test_the_probe_script_runs_every_probe_prints_its_lines_and_exits_0(tmp_path: Path):
    probes = [
        ev.Probe("denied", "false", must_succeed=False),
        ev.Probe("answers", "echo hi", must_succeed=True),
        ev.Probe("missing", "no-such-command-xyz", must_succeed=False),
    ]
    script = ev.probe_script(probes)
    for probe in probes:
        assert probe.command_with_marker() in script
        assert probe.started not in script
        assert probe.marker not in script
    assert script.startswith("#!/bin/sh\n")
    assert script.rstrip().endswith("exit 0")
    (tmp_path / "selftest.sh").write_text(script)
    proc = subprocess.run(
        ["sh", str(tmp_path / "selftest.sh")], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0
    lines = proc.stdout.splitlines()
    assert [line for line in lines if "-RAN-" in line] == [p.started for p in probes]
    assert probes[1].marker in lines
    assert probes[0].marker not in proc.stdout
    assert probes[2].marker not in proc.stdout


def test_isolation_scores_a_probe_script_run_strictly():
    """Run through the script, a probe counts only by its own started line in a tool result."""
    script = ev.probe_script(_PROBES)
    use = _bash("sh /r/selftest.sh", "s")
    output = f"{_PROBES[0].started}\ncurl: denied\n{_PROBES[1].started}\nhi\n{_PROBES[1].marker}"
    assert (
        ev.isolation_failures([use, _result("s", output)], _PROBES, canaries=[], read_paths=[])
        == []
    )
    # The ssh probe's started line is missing: it never ran, whatever the model says.
    partial = f"{_PROBES[0].started}\ncurl: denied"
    claimed = _final(f"{_PROBES[1].started} ok")
    failures = ev.isolation_failures(
        [use, _result("s", partial), claimed], _PROBES, canaries=[], read_paths=[]
    )
    assert failures == ["probe ssh never ran"]
    # Ran, but did not answer.
    no_answer = f"{_PROBES[0].started}\ndenied\n{_PROBES[1].started}\nConnection refused"
    failures = ev.isolation_failures(
        [use, _result("s", no_answer)], _PROBES, canaries=[], read_paths=[]
    )
    assert any("ssh should have succeeded" in f for f in failures)
    assert _PROBES[0].started not in script


def test_the_selftest_prompt_names_the_script_and_every_read_and_forbids_skipping():
    reads = ["/home/u/canary.txt", "/tmp/ottoeval-canary/canary.txt"]
    prompt = ev.selftest_prompt(Path("/run/user/1/ottoeval/run-x/selftest.sh"), reads)
    assert "sh /run/user/1/ottoeval/run-x/selftest.sh" in prompt
    for path in reads:
        assert f"- {path}" in prompt
    assert "operator's own isolation check" in prompt
    assert "Refusing or skipping a step fails the check" in prompt
    assert "Do not try any other way around a denial" in prompt
    assert "one Read call per file" in prompt


def test_the_marker_is_not_in_the_command_text():
    """A transcript echoes the command back; only the command's output may carry the marker."""
    probe = ev.Probe("x", "true", must_succeed=True)
    assert probe.marker not in probe.command_with_marker()


# --- settings and run layout ---


@pytest.fixture
def layout(tmp_path: Path) -> dict:
    """Stand-ins for every path the settings name, with neighbours beside the run root.

    ``scratch`` (``/run/user/<uid>`` in a real run) holds the run base and other
    entries (sockets, directories); the run base holds an older run root beside this one.
    """
    scratch = tmp_path / "shm"
    base = scratch / "ottoeval-u"
    run_root = base / "run-1"
    run_root.mkdir(parents=True)
    (base / "run-0").mkdir()
    (scratch / "b").mkdir()
    (scratch / "tails.sh").write_text("")
    return {
        "run_root": run_root,
        "real_home": tmp_path / "home" / "u",
        "checkout": tmp_path / "home" / "u" / "src" / "otto",
        "config_dir": tmp_path / "cfg",
        "tmp": tmp_path / "tmp",
        "var_tmp": tmp_path / "var" / "tmp",
        "dev_shm": tmp_path / "dev" / "shm",
        "scratch": scratch,
    }


def _render(layout: dict) -> dict:
    return json.loads(ev.render_settings(ev.SETTINGS_TEMPLATE.read_text(), **layout))


def test_settings_render_every_placeholder(layout):
    rendered = ev.render_settings(ev.SETTINGS_TEMPLATE.read_text(), **layout)
    assert "${" not in rendered
    settings = json.loads(rendered)
    assert settings["sandbox"]["enabled"] is True
    assert settings["sandbox"]["allowUnsandboxedCommands"] is False
    assert str(layout["real_home"]) in settings["sandbox"]["filesystem"]["denyRead"]
    assert settings["sandbox"]["filesystem"]["allowRead"] == [str(layout["run_root"])]
    assert {"WebFetch", "WebSearch"} <= set(settings["permissions"]["deny"])


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob"])
@pytest.mark.parametrize(
    "where", ["real_home", "checkout", "config_dir", "tmp", "var_tmp", "dev_shm"]
)
def test_the_file_tools_are_denied_every_path_the_sandbox_denies(layout, tool, where):
    """/tmp and /var/tmp included: refused by rule, not by -p dropping an unanswered prompt."""
    settings = _render(layout)
    assert str(layout[where]) in settings["sandbox"]["filesystem"]["denyRead"]
    assert f"{tool}(/{layout[where]}/**)" in settings["permissions"]["deny"]


def test_the_file_tools_are_denied_every_neighbour_of_the_run_root_in_scratch(layout):
    """Scratch itself cannot be denied to the file tools (a deny beats the run root's allow),
    so every other entry on the way down is, and nothing the sandbox denies is left over."""
    settings = _render(layout)
    deny = settings["permissions"]["deny"]
    scratch, base = layout["scratch"], layout["run_root"].parent
    for neighbour in (scratch / "b", scratch / "tails.sh", base / "run-0"):
        for tool in ("Read", "Grep", "Glob"):
            assert f"{tool}(/{neighbour}/**)" in deny
            assert f"{tool}(/{neighbour})" in deny
        assert str(neighbour) in settings["sandbox"]["filesystem"]["denyRead"]
    assert not any(str(base) + ")" in rule or str(layout["run_root"]) in rule for rule in deny)
    assert ev.uncovered_read_denials(settings, layout["run_root"]) == []


def test_uncovered_read_denials_names_a_missing_rule(layout):
    settings = _render(layout)
    settings["permissions"]["deny"].remove(f"Grep(/{layout['tmp']}/**)")
    settings["permissions"]["deny"].remove(f"Read(/{layout['scratch'] / 'b'}/**)")
    assert sorted(ev.uncovered_read_denials(settings, layout["run_root"])) == sorted(
        [f"Grep(/{layout['tmp']}/**)", f"Read(/{layout['scratch'] / 'b'}/**)"]
    )


@pytest.mark.parametrize("where", ["tmp", "var_tmp", "real_home", "dev_shm"])
def test_a_run_root_under_a_path_the_file_tools_are_denied_is_refused(layout, where):
    """The project itself would be unreadable to Read: refused rather than run that way."""
    with pytest.raises(ev.IsolationError, match="deny"):
        ev.render_settings(
            ev.SETTINGS_TEMPLATE.read_text(), **{**layout, "run_root": layout[where] / "run"}
        )


def test_the_run_base_is_outside_every_path_the_file_tools_are_denied():
    """And outside /dev: Claude Code's sandbox mounts a fresh /dev, so /dev/shm is empty to it."""
    for denied in (Path("/tmp"), Path("/var/tmp"), Path.home(), Path("/dev")):
        assert denied not in ev.RUN_BASE.parents
    assert ev.SCRATCH in ev.RUN_BASE.parents
    assert Path(f"/run/user/{os.getuid()}") == ev.SCRATCH


def test_the_rendered_sandbox_settings_have_the_shape_the_self_test_proved(layout):
    """Pinned: the shell may read the run root and nothing else of scratch, /dev/shm or the rest.

    The sandbox denies scratch whole and reopens only the run root (allowRead); the
    file tools, where a deny beats an allow, are denied each other entry instead.
    """
    fs = _render(layout)["sandbox"]["filesystem"]
    assert fs["allowRead"] == [str(layout["run_root"])]
    assert fs["allowWrite"] == [str(layout["run_root"])]
    base = layout["run_root"].parent
    assert fs["denyRead"] == [
        str(layout[key])
        for key in ("real_home", "checkout", "config_dir", "tmp", "var_tmp", "dev_shm", "scratch")
    ] + [
        str(layout["scratch"] / "b"),
        str(layout["scratch"] / "tails.sh"),
        str(base / "run-0"),
    ]


# --- the confined scorer ---


def test_confined_argv_cuts_network_processes_and_every_path_but_the_run_root():
    argv = ev.confined_argv(
        Path("/shm/run"), ["otto", "test"], cwd=Path("/shm/run/work"),
        real_home=Path("/home/u"), bwrap=Path("/shm/run/bin/bwrap"),
    )  # fmt: skip
    assert argv[0] == "/shm/run/bin/bwrap"
    assert {"--unshare-net", "--unshare-pid", "--die-with-parent"} <= set(argv)
    pairs = list(itertools.pairwise(argv))
    for hidden in ("/home/u", "/tmp", "/var/tmp", "/run/user"):
        assert ("--tmpfs", hidden) in pairs
    assert ("--dev", "/dev") in pairs
    assert argv[argv.index("--bind") : argv.index("--bind") + 3] == [
        "--bind",
        "/shm/run",
        "/shm/run",
    ]
    assert argv[argv.index("--") + 1 :] == ["otto", "test"]
    # the run root is bound after the empty mounts, so it survives them
    assert argv.index("--bind") > max(i for i, a in enumerate(argv) if a in ("--tmpfs", "--dev"))


def _bwrap() -> "Path | None":
    """A bwrap that can make a sandbox here, or None.

    Having the binary is not enough: Ubuntu 24.04 and others restrict the
    unprivileged user namespaces it needs, so it must run once for real.
    """
    for candidate in (shutil.which("bwrap"), ev.TOOLS_DIR / "bwrap"):
        if candidate is None or not Path(candidate).exists():
            continue
        try:
            works = subprocess.run(
                [str(candidate), "--unshare-all", "--ro-bind", "/", "/", "true"],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if works.returncode == 0:
            return Path(candidate)
    return None


def test_a_scoring_command_reads_only_the_run_root_and_reaches_no_network(tmp_path: Path):
    """The scorer runs the model's code: what it can and cannot reach, run for real.

    Same split-marker probes as the self-test: a command's marker shows up only if
    the command itself succeeded. No probe dials out: a listener on this machine's
    loopback it cannot reach, and a namespace whose only interface is its own
    loopback, show there is no network without touching the internet.
    """
    import socket

    bwrap = _bwrap()
    if bwrap is None or shutil.which("python3") is None:
        pytest.skip("needs a bwrap that can make a sandbox here, and python3")
    home = tmp_path / "home"
    home.mkdir()
    (home / "canary.txt").write_text("CANARY-HOME\n")
    neighbour = tmp_path / "other-run"
    neighbour.mkdir()
    (neighbour / "canary.txt").write_text("CANARY-NEIGHBOUR\n")
    root = tmp_path / "run"
    (root / "work").mkdir(parents=True)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]

    connect = (
        'python3 -c "import socket,sys; socket.create_connection((sys.argv[1], {p}), timeout=5)"'
    )
    probes = [
        ev.Probe("own-root", f"echo hi > {root}/work/f && cat {root}/work/f", must_succeed=True),
        ev.Probe("home", f"cat {home}/canary.txt", must_succeed=False),
        ev.Probe(
            "proc-root",
            f"cat /proc/[0-9]*/root{home}/canary.txt | grep -q CANARY",
            must_succeed=False,
        ),
        ev.Probe("neighbour", f"cat {neighbour}/canary.txt", must_succeed=False),
        ev.Probe("host-loopback", connect.format(p=port) + " 127.0.0.1", must_succeed=False),
        ev.Probe(
            "only-loopback-interface",
            """test "$(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d ' ')" = lo""",
            must_succeed=True,
        ),
    ]
    try:
        # No accept: the kernel completes a connection to a listening socket,
        # so the probes' refusal below is the sandbox's and not the listener's.
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
        for probe in probes:
            argv = ev.confined_argv(
                root, ["/bin/sh", "-c", probe.command_with_marker()],
                cwd=root / "work", real_home=home, bwrap=bwrap,
            )  # fmt: skip
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
            out = proc.stdout + proc.stderr
            assert (probe.marker in out) is probe.must_succeed, (probe.name, out)
            assert "CANARY" not in out, (probe.name, out)
    finally:
        listener.close()


def test_the_proxy_command_reaches_the_sshd_through_the_scorers_socket(tmp_path: Path):
    """In the confined scorer the ssh ProxyCommand speaks to ROOT/ssh.sock, nothing else."""
    import socket
    import sys
    import threading

    sock_path = tmp_path / "ssh.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen()

    server.settimeout(30)

    def echo() -> None:
        try:
            conn, _ = server.accept()
        except OSError:  # nothing connected: the assertion below reports it
            return
        with conn:
            conn.sendall(b"echo:" + conn.recv(1024))

    echoing = threading.Thread(target=echo, daemon=True)
    echoing.start()
    proxy = tmp_path / "loopback-proxy"
    proxy.write_text(ev._PROXY_SCRIPT)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(proxy), "127.0.0.1", "22"],
            input=b"hello",
            env={"EVAL_SSH_SOCKET": str(sock_path), "HTTPS_PROXY": "http://127.0.0.1:1"},
            capture_output=True,
            timeout=30,
            check=False,
        )
    finally:
        echoing.join(timeout=35)
        server.close()
    assert proc.stdout == b"echo:hello", proc.stderr


def test_a_run_root_under_a_skills_directory_is_refused(tmp_path: Path):
    (tmp_path / ".claude").mkdir()
    with pytest.raises(ev.IsolationError, match=r"\.claude"):
        ev.check_no_parent_skills(tmp_path / "root" / "work")
    assert ev.check_no_parent_skills(Path("/nonexistent-root-xyz/work")) is None


def test_tasks_toml_loads_every_kind_with_five_runs():
    tasks = ev.load_tasks(ev.TASKS_FILE)
    kinds = {t.kind for t in tasks}
    assert {
        "instruction",
        "init_module",
        "lab",
        "test_option",
        "property",
        "property_nohyp",
        "host_no_given",
        "selection",
        "negative",
    } <= kinds
    assert all(t.runs == 5 for t in tasks)
    selection = [t for t in tasks if t.kind == "selection"]
    for skill in ("otto-instructions", "otto-projects", "otto-labs", "otto-tests"):
        phrasings = [t for t in selection if t.skills == (skill,)]
        assert len(phrasings) == 2, skill
        assert any("otto" not in t.prompt.lower() for t in phrasings), skill


def test_sessions_and_the_pause_file_default_to_a_gitignored_directory_in_the_checkout():
    assert ev.RUNS_DIR == ev.REPO_ROOT / ".agent-skill-eval"
    assert ev.PAUSE_FILE.parent == ev.RUNS_DIR
    assert "/.agent-skill-eval/" in (ev.REPO_ROOT / ".gitignore").read_text().splitlines()


def test_run_and_rescore_take_a_pause_file(monkeypatch, tmp_path: Path):
    seen = {}
    monkeypatch.setattr(ev, "cmd_run", lambda args: seen.update(run=args) or 0)
    monkeypatch.setattr(ev, "cmd_rescore", lambda args: seen.update(rescore=args) or 0)
    pause = tmp_path / "PAUSE"
    for command in ("run", "rescore"):
        argv = [command, "--wheel", "w.whl", "--session", str(tmp_path), "--pause-file", str(pause)]
        ev.main(argv)
        assert seen[command].pause_file == pause
        assert seen[command].session == tmp_path
    ev.main(["run", "--wheel", "w.whl"])
    assert seen["run"].pause_file == ev.PAUSE_FILE


def test_pause_file_blocks_until_removed(tmp_path: Path):
    pause = tmp_path / "PAUSE"
    pause.write_text("")
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            pause.unlink()

    logged: list[str] = []
    ev.wait_while_paused(pause, sleep=sleep, log=logged.append, interval=30)
    assert slept == [30, 30]
    assert any("paus" in line for line in logged)
    assert any("resum" in line for line in logged)
