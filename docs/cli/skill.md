# otto skill

*Reference.*

Install otto's agent skills into a project, so an AI coding agent working there
writes otto code the way otto expects. `otto skill install` copies the four
skills that ship with otto into `.agents/skills/` under the project root, and
with `--claude` also links each one into `.claude/skills/`, where Claude Code
looks. Run it again after upgrading otto to bring the skills up to date;
`--check` changes nothing and exits 1 naming each skill that differs from the
ones this otto ships. What the skills are for, and how to keep them with your
project, is in {doc}`../setup/ai-agents`.

When `skill` is the first word on the command line (`otto skill …`), the
command loads no project, so it runs even when a project on `OTTOPATH` fails
to load. With a global option before it (`otto --lab X skill …`), projects
load as they do for any other command.

The install does not check that the directory is an otto project. When it has
no `.otto/`, the skills are installed anyway, and a note on standard error
says no otto project was found there; the exit code is the same.

```{raw} html
:file: ../_static/generated/termynal/help-skill.html
```

```{literalinclude} ../examples/captures/help-skill-install.txt
:language: text
```
