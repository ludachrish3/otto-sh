# Developing with AI agents

*How-to guide.*

Give an AI coding agent what it needs to write otto code for your project
(instructions, settings, lab files and tests) with less searching and guessing.

otto ships four **agent skills**: short Markdown files of guidance, one per
everyday job, that a coding agent reads on its own when the job comes up. Each one
holds what the agent needs for its job (the rules, a worked example, the
commands that check the result and the mistakes to avoid), so the agent does
not have to read these docs or guess from other tools. They are written for
small models, the ones that struggle most with a tool as broad as otto, and
they work with no network: everything they point at is in the skill, in your
project, or in the otto installed in your project's environment.

The skills come in otto's own package, so they always describe the otto you
have installed. `otto skill install` copies them into your project.

## What the four skills cover

| Skill | The agent loads it to |
|---|---|
| `otto-instructions` | write or fix an instruction, the async function that becomes an `otto run <name>` command, with its flags and the host calls it makes |
| `otto-projects` | set up or fix a project: `.otto/settings.toml`, `OTTOPATH`, init modules and `otto init` |
| `otto-labs` | describe hosts and labs: a lab file, its host entries, the `[[lab.sources]]` entry that reads it, and checking a host |
| `otto-tests` | write, select and run test suites under `otto test`: otto's fixtures, hosts in a test, test options and property-based tests |

## Install the skills

From your project's root, the directory that holds `.otto/`, run
`otto skill install`. To install into a project other than the current
directory, add `--path DIR`, as here:

```{literalinclude} ../examples/captures/skills-install.txt
:language: text
```

Each skill lands in its own directory under `.agents/skills/`, such as
`.agents/skills/otto-tests/SKILL.md`, where coding agents that support skills
look for them (Claude Code looks elsewhere; see below).

`otto skill install` loads no project and runs none of your code, so it works
even when your project is broken, which is when an agent most needs the
skills. (That holds when nothing comes between `otto` and `skill` on the
command line.)

### With Claude Code

Claude Code looks for skills in `.claude/skills/` instead. Add `--claude`:

```{literalinclude} ../examples/captures/skills-install-claude.txt
:language: text
```

The skills are still copied once, into `.agents/skills/`; `--claude` adds a
link to each one in `.claude/skills/`, so both places always hold the same
version. Where your system cannot make symbolic links (Windows without
Developer Mode), the command refuses before changing anything and says how to
fix it; install without `--claude` there.

### Agents that load no skills

Some coding agents read only their own instructions file and never look for
skills. The last line `otto skill install` prints is for them: add the part after
its colon to that agent's instructions file, so it reads the right skill when it
works on otto code:

```text
for otto work, read .agents/skills/<name>/SKILL.md
```

Keep `<name>` as it is: the agent finds the four names by listing
`.agents/skills/`. So that it need not guess which skill fits the job, you can
paste this instead:

```text
For otto work, read the matching file first:
- an `otto run` instruction: .agents/skills/otto-instructions/SKILL.md
- .otto/settings.toml, OTTOPATH, init modules: .agents/skills/otto-projects/SKILL.md
- lab files and hosts: .agents/skills/otto-labs/SKILL.md
- tests under `otto test`: .agents/skills/otto-tests/SKILL.md
```

## Commit the skills

Commit `.agents/skills/` (and `.claude/skills/` if you used `--claude`) beside
the file that pins your project's otto version (see
[Recommended: manage otto as a project dependency](../installation.md#recommended-manage-otto-as-a-project-dependency)).
Everyone who clones the project then gets skills that match the otto it runs,
and so does their agent. On Windows, Git's `core.autocrlf` rewrites the
skills' line endings on checkout, and `--check` then reports each one `stale`;
a `.gitattributes` line `.agents/skills/** -text` keeps them byte for byte.

The installed skills are otto's, not yours: do not edit them. The next install
replaces each one with otto's version, so a change there would not last. To
give your agent your project's own rules, write a skill of your own with a
different name; otto never touches a skill it did not install. If a skill of
yours already uses one of otto's four names, the install refuses, naming it,
and writes nothing.

## Upgrade after upgrading otto

Run the same command again after you upgrade otto, with the same flags you
installed with. Here one skill differed from the version this otto ships and
another was missing:

```{literalinclude} ../examples/captures/skills-install-again.txt
:language: text
```

Each skill is reported as `installed` (it was not there), `upgraded` (it
differed from the version this otto ships, and was replaced) or `unchanged`.

## Check the skills in CI

`--check` writes nothing. It compares the project's skills with the ones the
installed otto ships, prints one line per difference, and exits 1 if there is
any. Here one skill was changed by hand and another deleted:

```{literalinclude} ../examples/captures/skills-install-check-drift.txt
:language: text
```

A skill is `missing` when it is not installed, `stale` when it differs from
this otto's version, and `foreign` when something that otto did not install
has its name. Add `--claude` to check the links in `.claude/skills/` too
(`link-missing`, `link-wrong`). When everything matches, it says so and
exits 0:

```{literalinclude} ../examples/captures/skills-install-check-clean.txt
:language: text
```

So a CI step that runs `otto skill install --check` fails when the skills
were never installed, someone upgraded otto without running
`otto skill install` again, or someone changed a skill by hand. Run it with the
same flags you install with.

## Remove the skills

Delete the four directories under `.agents/skills/` (`otto-instructions`,
`otto-projects`, `otto-labs` and `otto-tests`) and, if you installed with
`--claude`, their links in `.claude/skills/`.

## Command options

```{literalinclude} ../examples/captures/help-skill-install.txt
:language: text
```

The full reference is {doc}`../cli/skill`.
