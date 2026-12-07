"""The four bundled agent skills: generated, within budget, self-contained, and carrying every fact.

The skills in ``src/otto/.agents/skills`` are generated from ``scripts/agent_skills`` by
``scripts/gen_agent_skills.py``. These guards fail when the committed copies drift from
their templates, sources or docs sections, outgrow the size ceiling, or lose a fact the
design fixes for their job (``scripts/agent_skills/facts.toml``).
"""

import re

import pytest
import tomli
import yaml

from otto._agent_skills import SKILL_NAMES
from scripts import gen_agent_skills as gen
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

ROOT = CHECKOUT_ROOT
FACTS = ROOT / gen.TEMPLATES / "facts.toml"
PREAMBLE = "preamble"
"""A fact whose ``skill`` is this sits in ``_preamble.md`` and so in every skill."""
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _committed() -> "dict[str, str]":
    return {
        name: (ROOT / gen.SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
        for name in SKILL_NAMES
    }


def _facts() -> "list[dict[str, str]]":
    return list(tomli.loads(FACTS.read_text(encoding="utf-8"))["fact"])


def _directive(line: str) -> "tuple[str, list[str]] | None":
    found = gen._DIRECTIVE.fullmatch(line.strip())
    if found is None:
        return None
    return found.group("kind"), found.group("args").split()


def _template_lines(name: str) -> "list[str]":
    """Return the lines of template *name* (``_preamble`` for the preamble)."""
    return (ROOT / gen.TEMPLATES / f"{name}.md").read_text(encoding="utf-8").splitlines()


def _block_after(lines: "list[str]", index: int) -> "tuple[str, list[str], str]":
    """Return the directive after the fact marker at *index*, and the text it expands from.

    Blank lines and other fact markers between the two are skipped, so several facts
    can share one source block. Plain text there is the template's own wording: the
    block is ``("template", [""], <that paragraph, up to the next blank line>)``.
    """
    for at in range(index + 1, len(lines)):
        parsed = _directive(lines[at])
        if not lines[at].strip() or (parsed is not None and parsed[0] == "fact"):
            continue
        if parsed is None:
            end = next((stop for stop in range(at, len(lines)) if not lines[stop].strip()), None)
            return "template", [""], "\n".join(lines[at:end])
        kind, args = parsed
        if kind == "derived":
            end = next(
                stop
                for stop in range(at + 1, len(lines))
                if (_directive(lines[stop]) or ("",))[0] == "end-derived"
            )
            return kind, args, "\n".join(lines[at + 1 : end])
        if kind == "fragment":
            raw = (ROOT / gen.FRAGMENTS / f"{args[0]}.md").read_text(encoding="utf-8")
            return kind, args, gen.flatten_roles(raw)
        if kind == "capture":
            options = dict(arg.split("=", 1) for arg in args[1:])
            raw = (ROOT / gen.CAPTURES / f"{args[0]}.txt").read_text(encoding="utf-8")
            picked = gen._pick_lines(raw.splitlines(), options.get("lines"), "test")
            return kind, args, "\n".join(picked)
        raise AssertionError(f"skill:{kind} at line {at + 1} is not a fact source")
    raise AssertionError("no source directive after the fact marker")


def test_generated_skills_match_committed():
    """A fresh generation equals the committed SKILL.md files, byte for byte."""
    generated = gen.generate(ROOT)
    assert sorted(generated) == sorted(SKILL_NAMES)
    stale = [name for name, text in _committed().items() if generated[name] != text]
    assert not stale, f"stale skills {stale}: run make agent-skills"


def test_each_skill_within_budget():
    """Each skill costs at most TOKEN_LIMIT estimated tokens (UTF-8 bytes / 3, rounded up)."""
    sizes = {name: gen.estimate_tokens(text) for name, text in _committed().items()}
    over = {name: size for name, size in sizes.items() if size > gen.TOKEN_LIMIT}
    assert not over, f"over {gen.TOKEN_LIMIT} tokens: {over} (all sizes: {sizes})"


def test_front_matter():
    """Front matter is YAML naming its directory, with a description and otto's metadata."""
    for name, text in _committed().items():
        head = text.split("---\n")[1]
        front = yaml.safe_load(head)
        assert front["name"] == name
        assert _NAME.fullmatch(name)
        assert len(name) <= 64
        assert isinstance(front["description"], str)
        assert 0 < len(front["description"]) <= 1024
        assert front["metadata"] == {"generator": "otto", "otto_version": gen.otto_version(ROOT)}
        assert all(isinstance(value, str) for value in front["metadata"].values())
        assert "metadata:\n  generator: otto\n" in head, "metadata must be a block-style map"


def test_every_fact_is_covered():
    """Each fact's marker sits on a block expanding from its source, and the skill says it."""
    committed = _committed()
    declared = gen.facts(ROOT)
    entries = _facts()
    ids = [entry["id"] for entry in entries]
    assert len(ids) == len(set(ids)), "a fact id is listed twice in facts.toml"
    preamble_ids = {entry["id"] for entry in entries if entry["skill"] == PREAMBLE}
    for name in SKILL_NAMES:
        own = {entry["id"] for entry in entries if entry["skill"] == name}
        assert set(declared[name]) == own | preamble_ids, f"{name}: markers vs facts.toml"
    for entry in entries:
        fact, skill, source = entry["id"], entry["skill"], entry["source"]
        assert entry["text"], fact
        assert entry["must_contain"], fact
        template = "_preamble" if skill == PREAMBLE else skill
        lines = _template_lines(template)
        markers = [i for i, line in enumerate(lines) if _directive(line) == ("fact", [fact])]
        assert len(markers) == 1, f"{fact}: one marker in {template}.md, found {len(markers)}"
        kind, args, block = _block_after(lines, markers[0])
        want_kind, _, want_arg = source.partition(":")
        assert (kind, args[0]) == (want_kind, want_arg), f"{fact}: source {source}, got {kind}"
        assert entry["must_contain"] in block, f"{fact}: {entry['must_contain']!r} not in {source}"
        for target in SKILL_NAMES if skill == PREAMBLE else [skill]:
            assert entry["must_contain"] in committed[target], f"{fact}: missing from {target}"


def _excerpt_directives() -> "list[tuple[str, str]]":
    """Return ``(skill, directive words)`` for every ``lines=A-B`` directive, preamble included."""
    found = []
    for template in [*gen._templates(ROOT), ROOT / gen.TEMPLATES / "_preamble.md"]:
        skill = PREAMBLE if template.stem == "_preamble" else template.stem
        for line in template.read_text(encoding="utf-8").splitlines():
            parsed = _directive(line)
            if parsed is not None and any(arg.startswith("lines=") for arg in parsed[1]):
                found.append((skill, " ".join([parsed[0], *parsed[1]])))
    return found


def test_every_excerpt_is_anchored():
    """Each ``lines=A-B`` excerpt still starts and ends where its facts.toml anchors say.

    A capture refresh or an example edit that moves the lines fails here, rather
    than silently shifting what the skill shows.
    """
    excerpts = tomli.loads(FACTS.read_text(encoding="utf-8"))["excerpt"]
    keys = [(entry["skill"], entry["directive"]) for entry in excerpts]
    assert len(keys) == len(set(keys)), "an excerpt is listed twice in facts.toml"
    assert sorted(keys) == sorted(_excerpt_directives()), "lines= directives vs facts.toml"
    for entry in excerpts:
        kind, arg, *options = entry["directive"].split()
        lines = dict(option.split("=", 1) for option in options)["lines"]
        path = ROOT / gen.CAPTURES / f"{arg}.txt" if kind == "capture" else ROOT / arg
        picked = gen._pick_lines(path.read_text(encoding="utf-8").splitlines(), lines, "test")
        where = f"{entry['skill']}: {entry['directive']}"
        assert entry["first"] in picked[0], f"{where}: first line is {picked[0]!r}"
        assert entry["last"] in picked[-1], f"{where}: last line is {picked[-1]!r}"
        if "contains" in entry:
            assert any(entry["contains"] in line for line in picked), where


def test_self_contained():
    """No URL but on a final Further reading line, and nothing of otto's own docs or process."""
    for name, text in _committed().items():
        lines = text.rstrip("\n").splitlines()
        body = lines[:-1] if lines[-1].startswith("Further reading") else lines
        assert not [line for line in body if "http" in line], (
            f"{name}: a URL outside further reading"
        )
        for banned in ("AGENTS.md", "contributing", "docs/"):
            assert banned not in text, f"{name} mentions {banned!r}"


def test_derived_blocks_current():
    """Every skill:derived block's docs section still has the sha it was stamped with."""
    for template in [*gen._templates(ROOT), ROOT / gen.TEMPLATES / "_preamble.md"]:
        for line in template.read_text(encoding="utf-8").splitlines():
            parsed = _directive(line)
            if parsed is None or parsed[0] != "derived":
                continue
            ref = parsed[1][0]
            stamped = dict(arg.split("=", 1) for arg in parsed[1][1:]).get("sha")
            assert stamped == gen.section_sha(ROOT, ref), (
                f"{template.name}: {ref} changed; review the summary, then "
                "python scripts/gen_agent_skills.py --stamp"
            )


def test_interpreter_one_liner_is_the_one_a_capture_runs():
    """The preamble's interpreter one-liner is what a capture runs through a link to ``otto``.

    ``skills-interpreter-through-link`` (``docs/examples/captures.toml``) runs it with
    ``otto`` on ``PATH`` as a link, the way a uv tool or pipx install puts it there,
    and fails unless it finds otto's package.
    """
    preamble = _template_lines("_preamble")
    one_liner = next(line for line in preamble if "readlink -f" in line)
    manifest = tomli.loads((ROOT / "docs" / "examples" / "captures.toml").read_text("utf-8"))
    capture = next(c for c in manifest["capture"] if c["id"] == "skills-interpreter-through-link")
    assert capture.get("record") is False
    assert one_liner in capture["argv"][-1]
