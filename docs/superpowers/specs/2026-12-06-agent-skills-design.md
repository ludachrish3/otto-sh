# Agent skills for developers who use otto (#970)

**Status:** design, reviewed by Astra and Fable (two rounds). **Issue:** #970
(with #1542 merged into it), milestone 0.22.0.

## Intent

A coding agent that helps someone *use* otto should get the four everyday jobs
right without the docs: writing an instruction, managing a project, describing
hosts and labs, and writing test suites. The agents that most need this are
**small models**: open-weight models and the smallest hosted ones, with a
context window of about **100,000 tokens**. They struggle with otto's breadth
and with long documentation; a large model with the docs in reach already copes.

So otto ships agent skills in its wheel, and `otto skill install` puts them into
a project, where the user's coding agent loads the right one on its own.

**Audience:** people who write instructions, tests, labs and settings against
otto. **Not** people who contribute to otto: nothing about otto's internals,
gate, release or test process goes in, and the skills neither repeat nor link
`AGENTS.md` or `docs/contributing.md`.

## Goals

- A small model finishes each of the four jobs from **one skill alone**, with
  no docs, no network and no other skill loaded.
- **Each skill costs at most about 8,000 tokens** when loaded (the guard's
  estimate, below), so it uses under a tenth of a 100k window. The ceiling is
  per skill (per job), not for the set.
- The skills **work air-gapped**: everything an answer needs is in the skill,
  in the project, or in the installed otto package in the user's venv.
- The skills **cannot silently drift** from otto: their examples, captures and
  behavioural rules come from the same tested sources the docs use, and a
  guard fails when either side changes without the other.
- The installed copy **always matches the installed otto**: re-running
  `otto skill install` replaces it in place.
- It installs with **otto alone**: no `uv`, no `uvx library-skills`, and it
  works even in a project that fails to load.

## Non-goals

- Monitors, the public API tiers, docker, coverage and the other areas, for
  now. The four jobs come first (maintainer direction, 2026-12-02).
- Facts about the user's own project (its instructions, labs and hosts by
  name). Each skill names the command that shows them instead; the agent runs
  it. Nothing project-specific, and so nothing secret, is ever written.
- Editing an installed skill (maintainer, 2026-12-06): it is a copy of what
  otto ships. Notes about a user's own project belong in a skill or file of
  their own, which otto never touches.
- An `uninstall` verb: removing the skills is deleting four directories.
- Teaching a model to contribute to otto.

## Anti-goals (a failure even if it works)

- A skill that sends the model to a URL, or into a long docs page, for the
  answer. A link may appear only as optional further reading.
- A skill that restates what the installed source already says. Docstrings,
  signatures and field lists are in the venv, and even small models read
  source well; a skill spends its tokens on what the source cannot tell them.
- A skill that points the model at a whole large file: a pointer is always
  bounded (below).
- A command or example in a skill that never ran.
- Two copies of the same skill that can disagree.

## Constraints

- **Layout:** the convention Typer ships and `library-skills` reads: inside the
  package, `otto/.agents/skills/<name>/SKILL.md`, each with YAML front matter
  holding `name` and `description` (Typer's
  `typer/.agents/skills/typer/SKILL.md`). The Agent Skills format allows an
  optional `metadata` map, and `library-skills` keeps it (Astra, checked
  against its installer). This keeps `uvx library-skills install --skill
  otto-…` working as a second route, without depending on it.
- **Where agents look:** most agents (Codex and others) read a project's
  `.agents/skills/`. Claude Code reads only `.claude/skills/`; its docs allow a
  skill entry there to be a symlink to a directory elsewhere, and it reads
  `SKILL.md` from the target (https://code.claude.com/docs/en/skills.md).
  Many small-model harnesses load no skills automatically at all.
- **Packaging:** `uv_build` (through `scripts/otto_build_backend.py`) packages
  everything under `src/otto`, the `.agents` dot-directory included; a wheel
  test still asserts it, and it is the first thing built.
- **Python floor 3.10**, and the import budget: the install command must not
  grow any other command's import cost.

## Approaches

Picked by the maintainer: **A**.

- **A. Four small skills.** `otto-instructions`, `otto-projects`,
  `otto-labs`, `otto-tests`, each its own `SKILL.md` and description. The
  agent's harness picks one by its description, so the model never has to
  find the right part itself, and each load stays inside the ceiling. Costs
  four entries in the agent's skill list and a short preamble repeated in each
  (generated once, so it cannot drift).
- **B. One skill with a router.** A short `SKILL.md` names four part files;
  the model opens the one it needs. One entry, but it relies on the model
  taking a second step, which small models skip more often, and each job also
  pays for the router.
- **C. One file with everything.** Typer's shape. Four jobs at about 5k
  tokens each do not fit one load: it breaks the ceiling.

## The design

### The four skills

| Skill | The job | Done when… (the skill's closing checklist) |
|---|---|---|
| `otto-instructions` | write a project instruction (an `otto run` verb), its options, and what it may call on hosts | `otto -n run <name>` exits 0 and shows the plan |
| `otto-projects` | manage a project: `.otto/settings.toml`, what goes in it, how a project is found (`OTTOPATH`), project scope | a new init module's verb appears in `otto run --help`; plain `otto init` (the doctor) is clean |
| `otto-labs` | hosts and labs: a lab file, host entries and their fields, reaching a remote host, checking it | the host is in `otto --lab L --list-hosts`, it probes, and its pin is in the lab |
| `otto-tests` | an otto test module, the fixtures and markers otto provides, running and selecting tests, and property-based tests with Hypothesis | `otto test --list-tests` shows it and a real run passes |

**Descriptions** carry observable triggers, not only the word "otto": a
`.otto/settings.toml` in the project, `from otto` imports, a `lab.json` or
`lab.jsonnet`, the `otto run` / `otto test` commands. They also carry mutual
boundaries (lab sources are `otto-labs`, not `otto-projects`; an options class
for an instruction is `otto-instructions`, one for tests `otto-tests`), so a
request about one job does not load another.

### The preamble every skill carries (generated, about 500–600 tokens)

1. What otto is, in two sentences.
2. **Before anything works** (Fable): the facts every job fails on first, with
   the real error line for the most common one:
   - otto finds a project only through `OTTOPATH` (the current directory is
     never searched), and says `no otto project found` otherwise;
   - global options go before the verb: `otto --lab L -n run name`;
   - registrations happen only in the modules `settings.toml` lists in
     `init`, importable from its `libs`;
   - a lab is reached through a `[[lab.sources]]` entry, and when the
     project declares `[project] lab_patterns`, the lab's name must match
     them (conditional, not universal: Astra).
3. Where the reference is: the installed otto package, and how to find it
   *with the project's own interpreter* (`otto` itself, or the project's
   `python`), plus the JSON schemas `otto init --schemas` writes into
   `.otto/schemas/` for field lists, when they exist.
4. The three other skills, by name, for the other jobs.

### What each skill holds, in order

1. **The preamble.**
2. **The common path, as one worked example, step by step,** with each
   newcomer mistake placed **beside the step where it bites** (not in a list
   at the end; small models copy the example and under-read what follows).
   Each mistake names the command that shows it (a `--list-*` listing, the
   doctor, a dry run) and the fix.
3. **What only the docs say**, short and flat: the shapes, rules and order
   that live in the docs, not the source. The per-job list is fixed below.
4. **The "done when" checklist**: the commands that verify the job.
5. **Where to look in the source**, last, as **bounded reads**: each pointer
   names a field, method or short span and is rendered as a command the model
   can run, such as `grep -n "class UnixHostSpec" <otto>/host/specs.py` then
   "read about 40 lines". The generator records each target's line span and
   checks it exists. A large upstream class never breaks generation (Astra);
   the pointer just names the part of it that matters.
6. Optionally, one line of further reading on the hosted docs, never the
   place the answer is.

### The docs-only facts each job carries

Fixed here so a later trim cannot drop one silently. The coverage matrix
(below) ties each to its source.

- **`otto-instructions` (about 4k tokens):** an instruction is `async def`
  (a sync one is a `TypeError`) and must not block (`asyncio.to_thread`);
  returning a `Result` or `None` sets the exit code; hosts come from
  `otto.lab` through `all_hosts(filter=)` and `get_host(id)`, and `local` is
  not in the fleet helpers; `run` is the persistent shell, `exec` independent
  and safe to gather; a result's `.only.output`, and truthiness is success;
  the three ways options reach an instruction, and `ctx.options(Cls)`; a
  parameter `show_env` is the flag `--show-env`. Out: coverage, file
  transfers, log modes.
- **`otto-projects` (about 4k):** `name` and `version` are required;
  `libs`, `tests` and `init`, with relative paths resolved against the project
  root; the startup order; tests cannot register anything; `[project]`
  `lab_patterns` and `host_patterns`; two clones of one project are refused;
  the user-level `~/.otto/settings.toml` and `key =` sources. Everything else
  goes to the schema pointer.
- **`otto-labs` (about 4–5k):** a lab exists only if it is in the `labs`
  table; elements contain hosts and a host's id comes from its element; a
  top-level `hosts` array is the old shape (named as a mistake: a model is
  likely to invent it); the minimal `[[lab.sources]]` snippet (this skill
  owns it); `--list-labs`, `--lab L --list-hosts`, `--show-lab`; probe, then
  paste the pin; a hop; combining labs with `+`; a lab name that matches no
  `lab_patterns` leaves the project inactive; Jsonnet in one line.
- **`otto-tests` (6–8k, Hypothesis at most about 1.5k of it):** no asyncio
  marker is needed; the fixtures `ctx`, `module_dir`, `test_dir`, `expect`,
  `monitor`; hosts do not come from `ctx`; an options class lives in an init
  module; a bare `otto test` runs nothing (names, `-m` or `--all`);
  `--list-tests` needs no lab; the order is random and `--seed` reproduces it;
  `pytest_asyncio.fixture`, and a class-scoped fixture on a class is a
  `@classmethod`. Out: log markup, `ensure` ordering, coverage.

The builder confirms each fact against the docs and source before it goes in;
a fact the docs do not actually state is dropped, not invented.

### `otto-tests` steers toward Hypothesis

Maintainer direction (2026-12-06): well-defined tests are property-based, and
small models and junior developers skip that unless told. The section states
the boundary first, so the model does not invent a parser to test or wrap a
host test in `@given`:

- **Where it fits, and where not:** logic a test can call without a host (a
  parser of a command's output, an options class's validation, a
  conversion). Tests that drive a host stay example-based: each generated
  example costs a command on a device, and the device's state carries over
  between examples.
- **Check first:** `import hypothesis` with the project's interpreter.
  Hypothesis is not an otto runtime dependency. If it is missing, suggest
  adding it to the project's test dependencies and ask before installing; if
  nothing can be installed (air-gapped), fall back to
  `@pytest.mark.parametrize` and say so.
- **One worked example:** a plain `def` `@given` property of a small output
  parser (async properties work under `otto test` too, but the example stays
  sync), generated from a tested example file.
- **The traps:** a property test takes no per-test fixture (`test_dir`,
  `expect`, `monitor`, `tmp_path`): Hypothesis's `function_scoped_fixture`
  health check refuses it, and the fixture is not reset between examples
  (autouse fixtures are fine). A host-free property needs no `@settings`
  (`max_examples` at most). A failure is reproduced from Hypothesis's printed
  falsifying example and its `.hypothesis/` database, not from
  `otto test --seed`; `.hypothesis/` goes in `.gitignore`. No
  `@pytest.mark.retry` on a property. A strategy that mostly generates
  invalid input and gets filtered away, and a property that only restates the
  implementation, are the two classic mistakes.
- **A strategy table** of about eight (`text`, `integers`, `lists`,
  `sampled_from`, `from_regex`, `builds`, `one_of`, `composite`), about 300
  tokens, instead of sending the model into Hypothesis's own source.

### Sources, generation and the drift guards

- **The example project:** the `otto init --all` scaffold (already captured,
  labless: `settings.toml`, `lab_data/lab.json`, `tests/test_example.py`,
  `pylib/<name>_instructions/__init__.py`), grown into a small tested example
  project for the skills, not the bed case study in
  `docs/examples/getting-started`. It gains the Hypothesis example test.
- **New labless captures** in `docs/examples/captures.toml` against the
  built-in `local` host: an instruction dry run, `--list-hosts`,
  `--list-tests`, a test run, and each newcomer mistake's showing command. A
  command shown without output runs through the same machinery with
  `record = false` (Astra), so it is executed, not just parsed. Today only a
  handful of the 129 captures are labless, so this set is new work.
- **Help text** is not inlined at generation time: the skill tells the model
  to run `otto <cmd> --help` itself. Where an excerpt is worth its tokens, it
  comes from a capture, which pins width and colour.
- **Behavioural rules are shared fragments** (Astra and Fable): a rule the
  docs already state short and normatively (the `OTTOPATH` paragraph and its
  error line, the settings field one-liners, the minimal lab, the options
  rule) becomes a named fragment that the docs page and the skill template
  both include, with the existing `# doc: begin/end` / template marker
  conventions. Skill-only editorial summaries declare the docs sections they
  derive from; the generator stores a hash of those sections, and the guard
  fails when one changes until the summary is re-stamped.
- **Templates** live in `scripts/agent_skills/` (one per skill, plus
  `_preamble.md`), expanded by `scripts/gen_agent_skills.py` into the
  committed `src/otto/.agents/skills/<name>/SKILL.md`.
- **Guards (unit tests):**
  - **drift:** a fresh generation equals the committed skills, byte for byte;
  - **source tracking:** no derived summary's source section has changed
    since it was stamped;
  - **coverage matrix:** every fact in the per-job lists above maps to a
    fragment, capture or template block, and the generated skill includes it;
  - **size (an estimate):** UTF-8 bytes ÷ 3, rounded up, at most 8,000 per
    skill. For ASCII this allows the same 24k characters as characters ÷ 4 at
    6,000, and it charges more for box-drawing and other non-ASCII output; the
    generator also strips table rules from captures. The ratio is calibrated
    once against two real small-model tokenizers during development and
    recorded on #970;
  - **front matter:** valid YAML; `name` matches its directory and the Agent
    Skills name pattern; `description` non-empty and at most 1,024
    characters; `metadata` a block-style map of strings carrying
    `generator: otto` and the otto version;
  - **self-contained:** no URL outside the further-reading line, and no
    reference to the docs tree, `AGENTS.md` or `docs/contributing.md`;
  - **in the wheel:** the built wheel carries all four `SKILL.md` files.
- A `make agent-skills` target regenerates them, wired where the other
  generated docs inputs are, so a change to an example, capture or fragment is
  followed by regeneration in the same commit.

### `otto skill install`

```text
otto skill install [--claude] [--path DIR] [--check]
```

- **Runs without loading any project** (Astra; Fable checked `main.py`):
  today `entry()` bootstraps every project on `OTTOPATH` before parsing
  argv, so a bad `OTTOPATH` or a project that fails to load would stop the
  command, and the agent fixing that project is the one that runs it. So
  `otto skill` gets an argv-prefix bypass beside the root-help branch (or in
  `otto._shim`), dispatching with no user code imported, and registers with
  `lab_free=True, output_dir=False, gate=False`.
- Copies the four bundled skills into `DIR/.agents/skills/<name>/`
  (`--path`, as on `otto init`, defaults to the current directory).
- `--claude` also makes `DIR/.claude/skills/<name>` a relative symlink to
  `../../.agents/skills/<name>`. One copy, two ways in; an upgrade updates
  both. **Where a symlink cannot be made** (Windows without the privilege),
  it **refuses**, before changing anything, naming the fix (Developer Mode or
  the symlink privilege, or install without `--claude`). A copy there would
  go stale on the next plain install.
- **One filesystem policy, shared by install and check** (Astra):
  - otto's own skill directory is one whose `SKILL.md` front matter carries
    `metadata.generator: otto`; otto's own `.claude` entry is exactly the
    relative symlink it makes;
  - every destination is inspected first, and anything that is not otto's (a
    user's skill of the same name, a foreign link, a malformed marker) is
    refused, naming it, before anything is written;
  - a dangling otto symlink is repaired;
  - nothing is ever written through a symlink's target;
  - each skill is staged beside its destination and swapped in, so an
    interrupted install never leaves half of a skill: each is the old one,
    the new one, or absent with its old copy beside it, and the next run
    repairs it (no atomic directory exchange is available portably);
  - the comparison is the exact file tree (an extra file counts).
- Each skill reports `installed`, `upgraded` (it differed from the bundled
  version) or `unchanged`. Edits are not supported, so a changed copy is just
  "different from the bundled version": no claim about local changes.
- `--check` writes nothing; it exits 1, naming each missing, stale or
  foreign skill (and with `--claude`, each missing or wrong link).
- **Thin CLI:** a private library, `otto._agent_skills`, owns the
  bundled-skill lookup (`importlib.resources`), the inspection, the copy and
  the links (`install_skills(path, *, claude=False)`,
  `check_skills(path, *, claude=False)`); the command parses arguments and
  calls it. Private, not public API: the CLI is the supported surface.
- After installing, it prints the one line to add to an agent's own
  instructions file for harnesses that load no skills on their own ("for otto
  work, read `.agents/skills/<name>/SKILL.md`").

### Docs

- **How-to:** `docs/setup/ai-agents.md`, "Developing with AI agents", under
  *Set up a project → How-to guides*: what the skills are for; the install
  command, with and without `--claude`; the line for harnesses that load no
  skills; committing the installed skills alongside the otto dependency pin;
  upgrading after an otto upgrade, and that `--check` reports a difference
  only when this otto's bundled skills differ from the installed ones; what
  the four skills cover.
- **Command reference:** `docs/cli/skill.md` for `otto skill install`.
- **"I want to…"** (`docs/tasks.md`), under *Get started*: a line pointing
  at installing the skills, such as "help an AI coding agent write otto code
  — {doc}`setup/ai-agents`".
- **Findability:** a task for the new page in
  `scripts/findability_tasks/setup.toml` (agree the order with any other
  branch adding tasks there).

### Evaluation

The goal is a small model, so the evaluation uses one, and scores mechanically.

- **Reader:** **Haiku through Claude Code**, headless, with the skills
  installed `--claude`, which also checks Claude Code's symlink discovery
  (maintainer, 2026-12-06). Known gap, recorded on #970: no open-weight
  reader, so the default `.agents/skills` path and small-model harness
  overhead are not measured; a later iteration can add one.
- **Isolation:** each run gets a throwaway `HOME` and settings, a filesystem
  boundary that leaves the otto checkout and any home or parent skills
  unreachable, web tools disallowed, and a shell with no network (loopback
  only). Denied access is tested to be denied. The full tool transcript of
  every run is recorded, and any network attempt fails the run.
- **The project:** the example scaffold, otto installed from the built
  wheel, all four skills installed, Hypothesis preinstalled (one variant
  without it checks the fallback). `local` serves the instruction and test
  work; a separate Unix host on a disposable loopback `sshd` serves the lab
  job, so lab membership, credentials, the probe and the pin are exercised
  for real.
- **Tasks are held out:** variants the skills' own examples do not show (an
  instruction with an option and a host filter, a second init module, a test
  with a fixture and an option, a parser with a seeded defect that the
  model's property must catch, and a host task where a `@given` is a
  failure). Selection is checked with two phrasings per skill, one of them
  without the word "otto", plus negatives (a plain pytest project loads
  none). The trail checks that the job's skill loaded and no other.
- **Scoring:** mechanical, from the artifacts: the dry run exits 0, the host
  is listed and probed, the test passes, the property fails on the seeded
  defect. Five runs per task (maintainer, 2026-12-06),
  reported as a pass rate beside a **no-skill baseline**, with the peak context of each run (over 100k fails
  it). The ratio of the size estimate to real token counts is recorded too.
- **Loop:** triage what failed, fix the template or source, regenerate,
  rerun. Results go on #970.

## Left to the builder

- The template directive syntax and the generator's internals.
- The exact `description` wording, judged by the selection checks.
- The argv bypass's exact place (`entry()` or `otto._shim`), after checking
  how bootstrap behaves with `OTTOPATH` unset.
- How the example scaffold grows, within the size ceiling.
- `--check`'s line format and the refusal wording.
- The eval harness's shape (a `scripts/` tool beside `findability.py`).

## Open questions for the maintainer

None. Settled 2026-12-06: Haiku is the only reader for now; five runs per
task and two phrasings per skill, to be iterated on later.
