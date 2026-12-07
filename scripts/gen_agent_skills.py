"""Expand the agent-skill templates in ``scripts/agent_skills/`` into the bundled ``SKILL.md``.

Each ``scripts/agent_skills/<name>.md`` (a name not starting with ``_``) is one skill,
written to ``src/otto/.agents/skills/<name>/SKILL.md``. A template opens with a ``---``
front-matter block holding ``name`` (equal to the file stem) and ``description``; the
generator appends a ``metadata`` map with ``generator: otto`` and ``otto_version`` (the
``[project] version`` of the checkout's ``pyproject.toml`` cut to ``X.Y.Z``, so neither
the installed build nor a dev suffix changes the files).

The body is copied line by line, except for directive lines. A directive is an HTML
comment that is the whole line:

``<!-- skill:preamble -->``
    ``scripts/agent_skills/_preamble.md``, itself expanded.
``<!-- skill:file PATH [lines=A-B] [lang=L] -->``
    A fenced block of a checkout file (lines A to B inclusive; the language defaults
    from the suffix).
``<!-- skill:capture ID [lines=A-B] -->``
    A fenced ``text`` block of ``docs/examples/captures/ID.txt``, lines picked first,
    then every table-rule line (box-drawing characters and blanks only) dropped.
``<!-- skill:fragment NAME -->``
    ``docs/examples/agent-skills/fragments/NAME.md`` inlined, each MyST role rendered
    as plain text: its explicit title, else the last path segment of its target. A
    sentence that is only ``See <role>.`` is dropped: without its link it says
    nothing.
``<!-- skill:pointer MODULE:QUALNAME [span=N] -->``
    A bounded read into otto's source: ``grep -n "^PREFIX" <otto>/REL.py`` then "read
    about N lines". PREFIX is the definition line's literal start, indentation
    included: ``class NAME(`` or ``class NAME:``, ``def NAME(``, ``async def NAME(``,
    ``NAME:`` (a field) or ``NAME =``. It must start exactly one line of the file, the
    definition's own; for ``Cls.meth`` that is unique only below its class, an ``awk``
    scoped to the (unique) class line is rendered instead. N defaults to the
    definition's length; one over :data:`SPAN_LIMIT` lines needs an explicit
    ``span=N`` (1 to the limit). Generation fails otherwise, and when the module is
    not otto's or QUALNAME is not defined in it.
``<!-- skill:derived DOCPATH#ANCHOR sha=HEX -->`` ... ``<!-- skill:end-derived -->``
    An editorial summary of a docs section, kept verbatim (no directive expansion
    inside). The section is found in DOCPATH by its MyST label line ``(ANCHOR)=`` (the
    section starts at the next heading) or by a heading whose slug is ANCHOR; it runs
    from that heading line up to, not including, the next heading of the same or a
    higher level, headings inside fenced code not counting. Generation fails unless
    HEX is the first 12 hex digits of the sha256 of that text; ``--stamp`` rewrites
    each HEX in the templates to the current value.
``<!-- skill:fact ID -->``
    No output; records that the skill carries fact ID, for the coverage guard.

A generated skill over :data:`TOKEN_LIMIT` estimated tokens fails generation.

Usage: ``python scripts/gen_agent_skills.py [--check | --stamp] [--root DIR]``. With no
flag it writes the skills; ``--check`` writes nothing and exits 1 naming each skill
whose committed file differs (``make agent-skills`` regenerates them).
"""

import argparse
import ast
import hashlib
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import tomli

import otto

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = Path("scripts") / "agent_skills"
SKILLS = Path("src") / "otto" / ".agents" / "skills"
CAPTURES = Path("docs") / "examples" / "captures"
FRAGMENTS = Path("docs") / "examples" / "agent-skills" / "fragments"
PACKAGE = Path(otto.__file__).resolve().parent
"""otto's package directory, the ``<otto>`` a pointer names."""
SPAN_LIMIT = 60
"""The longest read a pointer may ask for; a longer definition needs ``span=N``."""
TOKEN_LIMIT = 8000
"""The size guard: at most this many estimated tokens per ``SKILL.md``."""

_DIRECTIVE = re.compile(r"<!-- skill:(?P<kind>[a-z-]+)(?P<args>(?: [^ ]+)*) -->")
_BOX_RULE = re.compile(r"^[\s─-╿]*[─-╿][\s─-╿]*$")
_ROLE = re.compile(r"\{[\w:-]+\}`(?P<body>[^`]*)`")
_SEE_ONLY = re.compile(r"(?:(?<=[.!?])|^)[ \t]*\n?[ \t]*See\s+\{[\w:-]+\}`[^`]*`\.", re.MULTILINE)
_TITLED = re.compile(r"(?P<title>.*?)\s*<(?P<target>[^<>]*)>$", re.DOTALL)
_HEADING = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<text>.*?)\s*#*\s*$")
_LABEL = re.compile(r"^\((?P<label>[^()\s]+)\)=\s*$")
_FENCE = re.compile(r"^\s*(?P<fence>`{3,}|~{3,})")
_LANGS = {
    ".py": "python",
    ".toml": "toml",
    ".json": "json",
    ".jsonnet": "jsonnet",
    ".md": "markdown",
}
_SHA_LEN = 12
_OPTIONS = {
    "preamble": set(),
    "file": {"lines", "lang"},
    "capture": {"lines"},
    "fragment": set(),
    "pointer": {"span"},
    "derived": {"sha"},
    "end-derived": set(),
    "fact": set(),
}
"""Each directive kind, to the ``key=value`` options it takes."""


class GenerationError(Exception):
    """A template cannot be expanded; the message names the template and the cause."""


@dataclass
class _Skill:
    text: str
    facts: "list[str]" = field(default_factory=list)


def otto_version(root: Path = ROOT) -> str:
    """Return the ``[project] version`` of *root*'s ``pyproject.toml`` as ``X.Y.Z``.

    Read from the checkout, not the installed otto, so the output depends only on
    the files under *root*; any dev or local suffix is dropped.
    """
    where = "pyproject.toml"
    try:
        version = tomli.loads(_read(root / where, where))["project"]["version"]
    except (tomli.TOMLDecodeError, KeyError, TypeError) as exc:
        raise GenerationError(f"{where}: no [project] version ({exc})") from exc
    found = re.match(r"\d+\.\d+\.\d+", str(version))
    if found is None:
        raise GenerationError(f"{where}: version {version!r} does not start with X.Y.Z")
    return found.group(0)


def estimate_tokens(text: str) -> int:
    """Estimate *text*'s token count: its UTF-8 bytes divided by 3, rounded up."""
    return math.ceil(len(text.encode("utf-8")) / 3)


def _args(raw: str, where: str) -> "tuple[list[str], dict[str, str]]":
    positional: list[str] = []
    options: dict[str, str] = {}
    for token in raw.split():
        key, eq, value = token.partition("=")
        if eq and re.fullmatch(r"[a-z]+", key):
            options[key] = value
        else:
            positional.append(token)
    if len(positional) > 1:
        raise GenerationError(f"{where}: more than one argument: {raw.strip()}")
    return positional, options


def _pick_lines(lines: "list[str]", spec: "str | None", where: str) -> "list[str]":
    if spec is None:
        return lines
    found = re.fullmatch(r"(\d+)-(\d+)", spec)
    if found is None:
        raise GenerationError(f"{where}: lines={spec} is not A-B")
    first, last = int(found.group(1)), int(found.group(2))
    if not 1 <= first <= last <= len(lines):
        raise GenerationError(f"{where}: lines={spec} is outside the file's {len(lines)} lines")
    return lines[first - 1 : last]


def _fenced(lines: "list[str]", lang: str) -> "list[str]":
    longest = max((len(run) for line in lines for run in re.findall(r"`{3,}", line)), default=2)
    fence = "`" * max(3, longest + 1)
    return [fence + lang, *lines, fence]


def _read(path: Path, where: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GenerationError(f"{where}: cannot read {path}: {exc.strerror}") from exc


def flatten_roles(text: str) -> str:
    """Return fragment *text* as plain text: ``See <role>.`` sentences dropped, roles flattened."""
    return _ROLE.sub(_role_text, _SEE_ONLY.sub("", text))


def _role_text(found: "re.Match[str]") -> str:
    body = found.group("body")
    titled = _TITLED.fullmatch(body)
    if titled is not None and titled.group("title"):
        return titled.group("title")
    target = (titled.group("target") if titled is not None else body).lstrip("~!")
    return target.rstrip("/").rsplit("/", 1)[-1]


def _module_file(module: str, where: str) -> Path:
    parts = module.split(".")
    if parts[0] != "otto" or not all(part.isidentifier() for part in parts):
        raise GenerationError(f"{where}: pointer module {module!r} is not part of otto")
    base = PACKAGE.joinpath(*parts[1:])
    candidates = (
        [base / "__init__.py"]
        if len(parts) == 1
        else [base.with_suffix(".py"), base / "__init__.py"]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise GenerationError(f"{where}: pointer module {module!r} has no source under otto")


def _line_prefix(node: ast.stmt, name: str, lines: "list[str]") -> str:
    """Return the literal text the definition's own line starts with, indentation included."""
    indent = lines[node.lineno - 1][: node.col_offset]
    if isinstance(node, ast.ClassDef):
        head = f"class {name}(" if node.bases or node.keywords else f"class {name}:"
    elif isinstance(node, ast.AsyncFunctionDef):
        head = f"async def {name}("
    elif isinstance(node, ast.FunctionDef):
        head = f"def {name}("
    else:
        head = f"{name}:" if isinstance(node, ast.AnnAssign) else f"{name} ="
    return indent + head


def _awk(prefix: str) -> str:
    return "/^" + prefix.replace("(", "\\(") + "/"


def _span(node: ast.stmt, qualname: str, options: "dict[str, str]", where: str) -> int:
    if "span" in options:
        given = options["span"]
        if not given.isdigit() or not 1 <= int(given) <= SPAN_LIMIT:
            raise GenerationError(
                f"{where}: span={given} must be a line count from 1 to {SPAN_LIMIT}"
            )
        return int(given)
    length = (node.end_lineno or node.lineno) - node.lineno + 1
    if length > SPAN_LIMIT:
        raise GenerationError(
            f"{where}: {qualname} is {length} lines long; name the part that matters "
            f"with span=N (N <= {SPAN_LIMIT}) or point at a smaller definition",
        )
    return length


def _pointer(spec: str, options: "dict[str, str]", where: str) -> str:
    module, colon, qualname = spec.partition(":")
    if not colon or not qualname:
        raise GenerationError(f"{where}: pointer {spec!r} is not MODULE:QUALNAME")
    path = _module_file(module, where)
    lines = path.read_text(encoding="utf-8").splitlines()
    missing = f"{where}: {qualname!r} is not defined in {module}"
    chain = qualname.split(".")
    nodes = [_child(ast.parse("\n".join(lines)).body, chain[0], missing)]
    for part in chain[1:]:
        nodes.append(_child(getattr(nodes[-1], "body", []), part, missing))
    node = nodes[-1]
    prefix = _line_prefix(node, chain[-1], lines)
    if not lines[node.lineno - 1].startswith(prefix):
        raise GenerationError(f"{where}: {qualname} is not alone on its line in {module}")
    span = _span(node, qualname, options, where)
    rel = path.relative_to(PACKAGE).as_posix()
    tail = f"then read about {span} line{'' if span == 1 else 's'}"
    matches = [number for number, line in enumerate(lines, start=1) if line.startswith(prefix)]
    if matches == [node.lineno]:
        return f'`grep -n "^{prefix}" <otto>/{rel}` {tail}'
    if len(nodes) > 1:
        parent = nodes[-2]
        outer = _line_prefix(parent, chain[-2], lines)
        outers = [number for number, line in enumerate(lines, start=1) if line.startswith(outer)]
        first = next(number for number in matches if number > parent.lineno)
        if outers == [parent.lineno] and first == node.lineno:
            scoped = f'{_awk(outer)}{{c=1}} c && {_awk(prefix)}{{print NR": "$0; exit}}'
            return f"`awk '{scoped}' <otto>/{rel}` {tail}"
    raise GenerationError(
        f"{where}: pointer {qualname}: {prefix.strip()!r} starts lines {matches} of "
        f"{rel}, not just line {node.lineno}; a pointer must find exactly one line",
    )


def _child(body: "list[ast.stmt]", name: str, error: str) -> ast.stmt:
    for child in body:
        if (
            isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and child.name == name
        ):
            return child
        if (
            isinstance(child, ast.AnnAssign)
            and isinstance(child.target, ast.Name)
            and child.target.id == name
        ):
            return child
        if isinstance(child, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in child.targets
        ):
            return child
    raise GenerationError(error)


def _slug(heading: str) -> str:
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def section_sha(root: Path, ref: str, where: str = "derived") -> str:
    """Return the first 12 hex digits of the sha256 of docs section *ref*, ``DOCPATH#ANCHOR``."""
    docpath, hash_, anchor = ref.partition("#")
    if not hash_ or not anchor:
        raise GenerationError(f"{where}: {ref!r} is not DOCPATH#ANCHOR")
    lines = _read(root / docpath, where).splitlines(keepends=True)
    start: "int | None" = None
    level = 0
    labelled = False
    fence: "str | None" = None
    for index, line in enumerate(lines):
        opened = _FENCE.match(line)
        if fence is not None:
            if (
                opened is not None
                and opened.group("fence")[0] == fence[0]
                and len(opened.group("fence")) >= len(fence)
            ):
                fence = None
            continue
        if opened is not None:
            fence = str(opened.group("fence"))
            continue
        label = _LABEL.match(line)
        if start is None and label is not None and label.group("label") == anchor:
            labelled = True
            continue
        heading = _HEADING.match(line)
        if heading is None:
            continue
        depth = len(heading.group("hashes"))
        if start is None:
            if labelled or _slug(heading.group("text")) == anchor:
                start, level = index, depth
        elif depth <= level:
            return hashlib.sha256("".join(lines[start:index]).encode("utf-8")).hexdigest()[
                :_SHA_LEN
            ]
    if start is None:
        raise GenerationError(f"{where}: no section {anchor!r} in {docpath}")
    return hashlib.sha256("".join(lines[start:]).encode("utf-8")).hexdigest()[:_SHA_LEN]


def _expand(
    root: Path, text: str, where: str, skill: _Skill, stamp: "dict[str, str] | None"
) -> "list[str]":
    out: list[str] = []
    derived: "str | None" = None
    for number, line in enumerate(text.splitlines(), start=1):
        at = f"{where}:{number}"
        directive = _DIRECTIVE.fullmatch(line.strip())
        if derived is not None:
            if directive is not None and directive.group("kind") == "end-derived":
                derived = None
            else:
                out.append(line)
            continue
        if directive is None:
            if "<!-- skill:" in line:
                raise GenerationError(
                    f"{at}: a skill directive must be the whole line: {line.strip()}"
                )
            out.append(line)
            continue
        kind = directive.group("kind")
        if kind not in _OPTIONS:
            raise GenerationError(f"{at}: unknown skill directive {kind!r}")
        positional, options = _args(directive.group("args"), at)
        unknown = sorted(set(options) - _OPTIONS[kind])
        if unknown:
            raise GenerationError(f"{at}: skill:{kind} takes no option {', '.join(unknown)}")
        if bool(positional) == (kind in ("preamble", "end-derived")):
            raise GenerationError(f"{at}: skill:{kind} has the wrong number of arguments")
        arg = positional[0] if positional else ""
        if kind == "preamble":
            preamble = root / TEMPLATES / "_preamble.md"
            out.extend(
                _expand(root, _read(preamble, at), str(TEMPLATES / "_preamble.md"), skill, stamp)
            )
        elif kind == "file":
            path = root / arg
            lines = _pick_lines(_read(path, at).splitlines(), options.get("lines"), at)
            out.extend(_fenced(lines, options.get("lang") or _LANGS.get(path.suffix, "text")))
        elif kind == "capture":
            lines = _pick_lines(
                _read(root / CAPTURES / f"{arg}.txt", at).splitlines(), options.get("lines"), at
            )
            out.extend(_fenced([kept for kept in lines if not _BOX_RULE.match(kept)], "text"))
        elif kind == "fragment":
            out.extend(flatten_roles(_read(root / FRAGMENTS / f"{arg}.md", at)).splitlines())
        elif kind == "pointer":
            out.append(_pointer(arg, options, at))
        elif kind == "derived":
            current = section_sha(root, arg, at)
            if stamp is not None:
                stamp[line] = re.sub(r" sha=\S*", "", line).replace(" -->", f" sha={current} -->")
            elif options.get("sha") != current:
                raise GenerationError(
                    f"{at}: docs section {arg} changed "
                    f"(sha {current}, stamped {options.get('sha')}); "
                    "review the summary, then run gen_agent_skills.py --stamp",
                )
            derived = arg
        elif kind == "fact":
            skill.facts.append(arg)
        else:
            raise GenerationError(f"{at}: skill:end-derived without a skill:derived")
    if derived is not None:
        raise GenerationError(f"{where}: skill:derived {derived} has no skill:end-derived")
    return out


def _front_matter(text: str, name: str, where: str) -> "tuple[list[str], str]":
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\n") != "---":
        raise GenerationError(f"{where}: no front matter (the first line is not ---)")
    for end in range(1, len(lines)):
        if lines[end].rstrip("\n") == "---":
            break
    else:
        raise GenerationError(f"{where}: front matter is not closed with ---")
    front = [line.rstrip("\n") for line in lines[1:end]]
    names = [
        line.split(":", 1)[1].strip().strip("\"'") for line in front if line.startswith("name:")
    ]
    if names != [name]:
        raise GenerationError(f"{where}: front-matter name must be {name!r}, the template's name")
    if any(line.startswith("metadata:") for line in front):
        raise GenerationError(f"{where}: front matter must not set metadata; the generator adds it")
    return front, "".join(lines[end + 1 :])


def _templates(root: Path) -> "list[Path]":
    return sorted(path for path in (root / TEMPLATES).glob("*.md") if not path.name.startswith("_"))


def _render(root: Path, template: Path, stamp: "dict[str, str] | None" = None) -> _Skill:
    name = template.stem
    where = str(TEMPLATES / template.name)
    front, body = _front_matter(_read(template, where), name, where)
    skill = _Skill("")
    expanded = "\n".join(_expand(root, body, where, skill, stamp)).strip("\n")
    head = [
        "---",
        *front,
        "metadata:",
        "  generator: otto",
        f'  otto_version: "{otto_version(root)}"',
        "---",
    ]
    skill.text = "\n".join(head) + "\n\n" + expanded + "\n"
    tokens = estimate_tokens(skill.text)
    if tokens > TOKEN_LIMIT:
        raise GenerationError(f"{name}: about {tokens} tokens, over the {TOKEN_LIMIT}-token limit")
    return skill


def generate(root: Path) -> "dict[str, str]":
    """Return each skill that has a template under *root*, name to its full ``SKILL.md`` text."""
    return {template.stem: _render(root, template).text for template in _templates(root)}


def facts(root: Path) -> "dict[str, list[str]]":
    """Return each skill's ``skill:fact`` ids, in template order."""
    return {template.stem: _render(root, template).facts for template in _templates(root)}


def _stamp(root: Path) -> None:
    """Re-stamp every ``skill:derived`` sha, in the templates and in the preamble they expand."""
    rewrites: dict[str, str] = {}
    for template in _templates(root):
        _render(root, template, rewrites)
    preamble = root / TEMPLATES / "_preamble.md"
    for path in [*_templates(root), *([preamble] if preamble.is_file() else [])]:
        text = path.read_text(encoding="utf-8")
        for old, new in rewrites.items():
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")


def main(argv: "list[str] | None" = None) -> int:
    """Write the skills, or with ``--check`` report the stale ones; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="write nothing; exit 1 naming each stale skill"
    )
    mode.add_argument(
        "--stamp", action="store_true", help="re-stamp every skill:derived sha, then write"
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout (default: this one)")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        if args.stamp:
            _stamp(root)
        skills = generate(root)
    except GenerationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    stale = 0
    for name, text in skills.items():
        rel = SKILLS / name / "SKILL.md"
        path = root / rel
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if current == text:
            continue
        if args.check:
            print(f"stale: {rel.as_posix()} (run make agent-skills)", file=sys.stderr)
            stale += 1
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {rel.as_posix()}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
