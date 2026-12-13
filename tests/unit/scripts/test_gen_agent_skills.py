"""gen_agent_skills: expand the agent-skill templates into SKILL.md files, and guard their drift."""

import hashlib
import subprocess
from pathlib import Path

import pytest

from scripts import gen_agent_skills as gen

pytestmark = pytest.mark.interpreter_agnostic

FRONT = '---\nname: otto-labs\ndescription: "Write otto lab files."\n---\n\n'


def _head() -> str:
    """Return the generated front matter of the fixture skill ``otto-labs``."""
    return (
        "---\n"
        "name: otto-labs\n"
        'description: "Write otto lab files."\n'
        "metadata:\n"
        "  generator: otto\n"
        '  otto_version: "9.8.7"\n'
        "---\n\n"
    )


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A checkout: pyproject, preamble, a capture, a fragment, a docs page and a source file."""
    pyproject = '[project]\nname = "otto-sh"\nversion = "9.8.7.dev3"\n'
    (tmp_path / "pyproject.toml").write_text(pyproject)
    skills = tmp_path / "scripts" / "agent_skills"
    skills.mkdir(parents=True)
    (skills / "_preamble.md").write_text("You are working on an otto project.\n")
    captures = tmp_path / "docs" / "examples" / "captures"
    captures.mkdir(parents=True)
    (captures / "demo.txt").write_text("$ otto demo\none\ntwo\nthree\n")
    fragments = tmp_path / "docs" / "examples" / "agent-skills" / "fragments"
    fragments.mkdir(parents=True)
    (fragments / "rule.md").write_text("Put the class in your **init module**.\n")
    guide = tmp_path / "docs" / "guide"
    guide.mkdir(parents=True)
    (guide / "labs.md").write_text(
        "# Labs\n\nIntro.\n\n(lab-shape)=\n## The lab shape\n\nA lab holds elements.\n\n"
        "```text\n# not a heading\n```\n\n### Detail\n\nMore.\n\n## Next\n\nOther.\n",
    )
    (tmp_path / "example.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\n")
    return tmp_path


def _template(checkout: Path, body: str, name: str = "otto-labs") -> Path:
    path = checkout / "scripts" / "agent_skills" / f"{name}.md"
    path.write_text(FRONT.replace("otto-labs", name) + body)
    return path


def _skill(checkout: Path, body: str) -> str:
    _template(checkout, body)
    return gen.generate(checkout)["otto-labs"]


def _section_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


LAB_SHAPE = (
    "## The lab shape\n\nA lab holds elements.\n\n"
    "```text\n# not a heading\n```\n\n### Detail\n\nMore.\n\n"
)


def test_front_matter_gains_generator_metadata(checkout):
    assert _skill(checkout, "Body.\n") == _head() + "Body.\n"


def test_otto_version_is_plain_release():
    assert gen.re.fullmatch(r"\d+\.\d+\.\d+", gen.otto_version())


def test_otto_version_comes_from_the_checkouts_pyproject(checkout):
    """The version is the checkout's, cut to X.Y.Z, whatever otto is installed."""
    assert gen.otto_version(checkout) == "9.8.7"
    assert gen.otto_version(checkout) != gen.otto_version()


def test_otto_version_without_a_project_version_fails(checkout):
    (checkout / "pyproject.toml").write_text('[project]\nname = "otto-sh"\n')
    with pytest.raises(gen.GenerationError, match=r"no \[project\] version"):
        gen.otto_version(checkout)


def test_only_skills_with_templates_are_generated(checkout):
    _template(checkout, "Body.\n")
    assert sorted(gen.generate(checkout)) == ["otto-labs"]


def test_name_must_match_template(checkout):
    path = checkout / "scripts" / "agent_skills" / "otto-tests.md"
    path.write_text(FRONT + "Body.\n")
    with pytest.raises(gen.GenerationError, match="otto-tests"):
        gen.generate(checkout)


def test_preamble(checkout):
    out = _skill(checkout, "<!-- skill:preamble -->\n\nBody.\n")
    assert out == _head() + "You are working on an otto project.\n\nBody.\n"


def test_file(checkout):
    out = _skill(checkout, "<!-- skill:file example.py lines=2-3 -->\n")
    assert out == _head() + "```python\nb = 2\nc = 3\n```\n"


def test_file_lang_override_and_whole_file(checkout):
    out = _skill(checkout, "<!-- skill:file example.py lang=text -->\n")
    assert out == _head() + "```text\na = 1\nb = 2\nc = 3\nd = 4\n```\n"


def test_missing_file_fails(checkout):
    _template(checkout, "<!-- skill:file nope.py -->\n")
    with pytest.raises(gen.GenerationError, match=r"nope\.py"):
        gen.generate(checkout)


def test_capture(checkout):
    out = _skill(checkout, "<!-- skill:capture demo lines=1-3 -->\n")
    assert out == _head() + "```text\n$ otto demo\none\ntwo\n```\n"


def test_box_rules_stripped(checkout):
    (checkout / "docs" / "examples" / "captures" / "table.txt").write_text(
        "$ otto init\n"
        "┏━━━━━┳━━━━┓\n"
        "┃ area┃ ok ┃\n"
        "┡━━━━━╇━━━━┩\n"
        "│ lab │ ✓  │\n"
        "└─────┴────┘\n"
        "╭─ Next ─╮\n"
        "│        │\n"
        "│  run   │\n"
        "╰────────╯\n"
        "\n"
        "done\n",
    )
    out = _skill(checkout, "<!-- skill:capture table -->\n")
    assert (
        out
        == _head()
        + "```text\n$ otto init\n┃ area┃ ok ┃\n│ lab │ ✓  │\n╭─ Next ─╮\n│  run   │\n\ndone\n```\n"
    )


def test_fragment(checkout):
    out = _skill(checkout, "<!-- skill:fragment rule -->\n")
    assert out == _head() + "Put the class in your **init module**.\n"


def test_fragment_myst_roles_become_plain_text(checkout):
    (checkout / "docs" / "examples" / "agent-skills" / "fragments" / "roles.md").write_text(
        "See {doc}`../cli/test/index`, {doc}`the labs guide <../guide/labs>` "
        "and {ref}`lab-shape`.\n",
    )
    out = _skill(checkout, "<!-- skill:fragment roles -->\n")
    assert out == _head() + "See index, the labs guide and lab-shape.\n"


@pytest.mark.parametrize(
    ("fragment", "rendered"),
    [
        (
            "Defaults to `[]`.  See\n  {doc}`otto test <../cli/test/index>`.\n\nNext.\n",
            "Defaults to `[]`.\n\nNext.\n",
        ),
        ("One.  See {ref}`lab-shape`. Two.\n", "One. Two.\n"),
        ("One.\nSee {doc}`../guide/labs`.\nTwo.\n", "One.\nTwo.\n"),
        ("See {doc}`the guide <../guide/labs>` for more.\n", "See the guide for more.\n"),
    ],
)
def test_fragment_drops_a_sentence_that_is_only_a_see_link(checkout, fragment, rendered):
    """``See <role>.`` alone says nothing once the link is plain text; other uses stay."""
    (checkout / "docs" / "examples" / "agent-skills" / "fragments" / "see.md").write_text(fragment)
    assert _skill(checkout, "<!-- skill:fragment see -->\n") == _head() + rendered


def test_pointer(checkout):
    out = _skill(checkout, "<!-- skill:pointer otto.version:get_version -->\n")
    pointer = '`grep -n "^def get_version(" <otto>/version.py` then read about 23 lines\n'
    assert out == _head() + pointer


def test_pointer_span_and_class(checkout):
    out = _skill(checkout, "<!-- skill:pointer otto._agent_skills:SkillInstallError span=12 -->\n")
    assert (
        out
        == _head()
        + '`grep -n "^class SkillInstallError(" <otto>/_agent_skills.py` then read about 12 lines\n'
    )


FAKE = """\
\"\"\"A fixture module.\"\"\"


class Spec:
    creds: list
    term: str


class Other:
    creds: dict

    def run(self):
        return 1


class Host(Other):
    def run(self):
        return 2

    async def stop(self):
        pass


def helper():
    return 3


def helper():
    return 4


class Long:
""" + "".join(f"    field_{n}: int\n" for n in range(70))


@pytest.fixture
def fake_otto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An ``otto`` package directory holding ``fake.py``, standing in for otto's own."""
    package = tmp_path / "fake_package" / "otto"
    package.mkdir(parents=True)
    (package / "fake.py").write_text(FAKE)
    monkeypatch.setattr(gen, "PACKAGE", package)
    return package / "fake.py"


def _pointer(checkout: Path, target: str) -> str:
    return _skill(checkout, f"<!-- skill:pointer {target} -->\n")[len(_head()) :]


def _run_rendered(rendered: str, source: Path) -> str:
    """Run a rendered pointer's command against *source*, as a shell would."""
    command = rendered.split("`")[1].replace("<otto>/fake.py", str(source))
    return subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize(
    ("target", "rendered", "line"),
    [
        (
            "otto.fake:Spec.term",
            '`grep -n "^    term:" <otto>/fake.py` then read about 1 line\n',
            6,
        ),
        (
            "otto.fake:Host.stop",
            '`grep -n "^    async def stop(" <otto>/fake.py` then read about 2 lines\n',
            20,
        ),
        ("otto.fake:Spec", '`grep -n "^class Spec:" <otto>/fake.py` then read about 3 lines\n', 4),
        ("otto.fake:Host", '`grep -n "^class Host(" <otto>/fake.py` then read about 6 lines\n', 16),
    ],
)
def test_pointer_finds_exactly_its_line(checkout, fake_otto, target, rendered, line):
    out = _pointer(checkout, target)
    assert out == rendered
    assert _run_rendered(out, fake_otto).split(":", 1)[0] == str(line)


def test_pointer_unique_only_with_its_class(checkout, fake_otto):
    out = _pointer(checkout, "otto.fake:Host.run")
    assert out == (
        "`awk '/^class Host\\(/{c=1} c && /^    def run\\(/{print NR\": \"$0; exit}' "
        "<otto>/fake.py` then read about 2 lines\n"
    )
    assert _run_rendered(out, fake_otto) == "17:     def run(self):\n"


def test_pointer_field_unique_only_with_its_class(checkout, fake_otto):
    out = _pointer(checkout, "otto.fake:Other.creds")
    assert _run_rendered(out, fake_otto) == "10:     creds: dict\n"


def test_pointer_to_duplicate_name_fails(checkout, fake_otto):
    _template(checkout, "<!-- skill:pointer otto.fake:helper -->\n")
    with pytest.raises(gen.GenerationError, match="exactly one line"):
        gen.generate(checkout)


def test_pointer_to_long_definition_needs_span(checkout, fake_otto):
    _template(checkout, "<!-- skill:pointer otto.fake:Long -->\n")
    with pytest.raises(gen.GenerationError, match=r"71 lines long.*span=N"):
        gen.generate(checkout)
    out = _pointer(checkout, "otto.fake:Long span=20")
    assert out == '`grep -n "^class Long:" <otto>/fake.py` then read about 20 lines\n'


@pytest.mark.parametrize("span", ["0", "61", "many"])
def test_pointer_span_out_of_range_fails(checkout, fake_otto, span):
    _template(checkout, f"<!-- skill:pointer otto.fake:Long span={span} -->\n")
    with pytest.raises(gen.GenerationError, match="1 to 60"):
        gen.generate(checkout)


def test_pointer_to_non_otto_module_fails(checkout):
    _template(checkout, "<!-- skill:pointer json:dumps -->\n")
    with pytest.raises(gen.GenerationError, match="json"):
        gen.generate(checkout)


def test_pointer_to_missing_name_fails(checkout):
    _template(checkout, "<!-- skill:pointer otto.version:no_such_name -->\n")
    with pytest.raises(gen.GenerationError, match="no_such_name"):
        gen.generate(checkout)


def test_derived_kept_verbatim(checkout):
    sha = _section_sha(LAB_SHAPE)
    body = (
        f"<!-- skill:derived docs/guide/labs.md#lab-shape sha={sha} -->\n"
        "A lab holds elements; <!-- not a directive --> kept.\n"
        "<!-- skill:end-derived -->\n"
    )
    assert (
        _skill(checkout, body) == _head() + "A lab holds elements; <!-- not a directive --> kept.\n"
    )


def test_derived_by_heading_slug(checkout):
    sha = _section_sha("## Next\n\nOther.\n")
    body = (
        f"<!-- skill:derived docs/guide/labs.md#next sha={sha} -->\nX\n<!-- skill:end-derived -->\n"
    )
    assert _skill(checkout, body) == _head() + "X\n"


def test_derived_sha_mismatch_fails_and_stamp_fixes(checkout):
    body = (
        "<!-- skill:derived docs/guide/labs.md#lab-shape sha=000000000000 -->\n"
        "X\n<!-- skill:end-derived -->\n"
    )
    template = _template(checkout, body)
    with pytest.raises(gen.GenerationError, match="lab-shape"):
        gen.generate(checkout)
    assert gen.main(["--root", str(checkout), "--check"]) == 1
    assert gen.main(["--root", str(checkout), "--stamp"]) == 0
    assert f"sha={_section_sha(LAB_SHAPE)}" in template.read_text()
    assert gen.generate(checkout)["otto-labs"] == _head() + "X\n"


def test_derived_unknown_anchor_fails(checkout):
    _template(
        checkout,
        "<!-- skill:derived docs/guide/labs.md#nope sha=0 -->\nX\n<!-- skill:end-derived -->\n",
    )
    with pytest.raises(gen.GenerationError, match="nope"):
        gen.generate(checkout)


def test_fact_is_invisible_and_recorded(checkout):
    _template(checkout, "<!-- skill:fact labs-table -->\nBody.\n")
    assert gen.generate(checkout)["otto-labs"] == _head() + "Body.\n"
    assert gen.facts(checkout) == {"otto-labs": ["labs-table"]}


def test_unknown_or_inline_directive_fails(checkout):
    _template(checkout, "<!-- skill:bogus x -->\n")
    with pytest.raises(gen.GenerationError, match="bogus"):
        gen.generate(checkout)
    _template(checkout, "text <!-- skill:fact x -->\n")
    with pytest.raises(gen.GenerationError, match="whole line"):
        gen.generate(checkout)


def test_estimate_tokens():
    assert gen.estimate_tokens("abc") == 1
    assert gen.estimate_tokens("━") == 1
    assert gen.estimate_tokens("abcd") == 2


def test_oversize_skill_fails(checkout):
    _template(checkout, "x" * (3 * gen.TOKEN_LIMIT + 1) + "\n")
    with pytest.raises(gen.GenerationError, match="tokens"):
        gen.generate(checkout)


def test_write_then_check_clean(checkout, capsys):
    _template(checkout, "Body.\n")
    assert gen.main(["--root", str(checkout)]) == 0
    written = checkout / "src" / "otto" / ".agents" / "skills" / "otto-labs" / "SKILL.md"
    assert written.read_text() == _head() + "Body.\n"
    assert gen.main(["--root", str(checkout), "--check"]) == 0


def test_check_reports_diff(checkout, capsys):
    _template(checkout, "Body.\n")
    assert gen.main(["--root", str(checkout)]) == 0
    _template(checkout, "Changed.\n")
    capsys.readouterr()
    assert gen.main(["--root", str(checkout), "--check"]) == 1
    err = capsys.readouterr().err
    assert "src/otto/.agents/skills/otto-labs/SKILL.md" in err
    assert "make agent-skills" in err


@pytest.mark.parametrize(
    ("directive", "error"),
    [
        ("<!-- skill:capture demo line=1-2 -->", "no option line"),
        ("<!-- skill:fragment -->", "number of arguments"),
        ("<!-- skill:preamble extra -->", "number of arguments"),
        ("<!-- skill:pointer otto.version:get_version span=many -->", "1 to 60"),
        ("<!-- skill:capture demo lines=3-9 -->", "outside"),
        ("<!-- skill:end-derived -->", "without a skill:derived"),
    ],
)
def test_malformed_directive_fails(checkout, directive, error):
    _template(checkout, directive + "\n")
    with pytest.raises(gen.GenerationError, match=error):
        gen.generate(checkout)


def test_derived_without_end_fails(checkout):
    sha = _section_sha(LAB_SHAPE)
    _template(checkout, f"<!-- skill:derived docs/guide/labs.md#lab-shape sha={sha} -->\nX\n")
    with pytest.raises(gen.GenerationError, match="no skill:end-derived"):
        gen.generate(checkout)


def test_stamp_adds_a_missing_sha(checkout):
    template = _template(
        checkout,
        "<!-- skill:derived docs/guide/labs.md#lab-shape -->\nX\n<!-- skill:end-derived -->\n",
    )
    assert gen.main(["--root", str(checkout), "--stamp"]) == 0
    assert f"#lab-shape sha={_section_sha(LAB_SHAPE)} -->" in template.read_text()


def test_stamp_reaches_the_preamble(checkout):
    preamble = checkout / "scripts" / "agent_skills" / "_preamble.md"
    preamble.write_text(
        "<!-- skill:derived docs/guide/labs.md#lab-shape sha=0 -->\nX\n<!-- skill:end-derived -->\n"
    )
    _template(checkout, "<!-- skill:preamble -->\n")
    assert gen.main(["--root", str(checkout), "--stamp"]) == 0
    assert f"#lab-shape sha={_section_sha(LAB_SHAPE)} -->" in preamble.read_text()
