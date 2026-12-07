# Set up a project

Scaffold a {term}`project` with `otto init` and build it out: its products,
tests, instructions and coverage.
To run the tests of a project that is already set up, see {doc}`../use/index`.

Install otto first: {doc}`../installation` (the quick install is three commands).
Then scaffold a project and reach your first {term}`host`: {doc}`shared-setup`.

```{toctree}
:caption: Tutorials
:maxdepth: 1

shared-setup
tracks/shell
tracks/kmod
tracks/embedded
tracks/docker
running-tests
running-instructions
```

```{toctree}
:caption: How-to guides
:maxdepth: 1

defining-products-and-tools
customizing-project-instructions
coverage
selecting-hosts
writing-tests
writing-instructions
ai-agents
options-classes
test-recipes
host-scopes
```

```{toctree}
:caption: Reference
:maxdepth: 1

options-advanced
project-instructions
test-reference
```

## Where to go next

- {ref}`team-setup-checklist` -- One-time setup when adopting otto for a team
- {doc}`../cli/host/index` -- `otto host`: what every host answers, and what each host family supports
- {doc}`../cli/index` -- Every `otto` command, one page per verb
- {doc}`../configuration/index` -- The project and {term}`lab` files every command reads
- {doc}`../extend/index` -- Extend otto: custom {term}`products <product>`, hosts, parsers, backends and library use
- {doc}`../cli/docker/use-cases` -- Docker compose services as lab hosts
- {doc}`../developing/bed-case-study/index` -- The checked-in project these pages' fragments come from
- {doc}`../api/index` -- Full API reference
