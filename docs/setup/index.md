# Set up a project

These pages take a {term}`project` from `otto init` to a working test suite:
its lab, products, tests, instructions and coverage. To run the tests of a
project someone else already set up, see {doc}`../use/index`.

Install otto first: {doc}`../installation` (the quick install is three
commands). Then follow the pages in this order:

1. **Reach your first {term}`host`.** {doc}`shared-setup` scaffolds a
   project, puts one host in its {term}`lab` and runs a command on it.
2. **Pick a track.** Each track builds a complete project for one kind of
   software: command-line tools ({doc}`tracks/shell`), a kernel module
   ({doc}`tracks/kmod`), a Zephyr extension ({doc}`tracks/embedded`) or tools
   in containers ({doc}`tracks/docker`).
3. **Write tests and instructions.** {doc}`running-tests` and
   {doc}`running-instructions` walk through your first of each;
   {doc}`writing-tests`, {doc}`test-recipes` and {doc}`writing-instructions`
   cover the rest.
4. **Measure what the tests ran.** {doc}`coverage` takes a product from an
   instrumented build to an HTML report.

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

## Find the page for your task

| You want to | Read |
| --- | --- |
| scaffold a project and run a first command | {doc}`shared-setup` |
| put your software on the lab's hosts | {doc}`defining-products-and-tools` |
| change what `install` or another shared command does for your project | {doc}`customizing-project-instructions` |
| add a flag of your own to otto's commands | {doc}`options-classes` |
| write a test, with markers, fixtures and logging | {doc}`writing-tests` |
| copy a working example for a common test need | {doc}`test-recipes` |
| look up a fixture, a marker or the `ensure` steps | {doc}`test-reference` |
| run the same code on every host, or one group of hosts | {doc}`selecting-hosts` |
| log in to a host once for the whole test run | {doc}`host-scopes` |
| add a command of your own under `otto run` | {doc}`writing-instructions` |
| collect code coverage from the lab | {doc}`coverage` |

## Where to go next

- {ref}`team-setup-checklist`: one-time setup when adopting otto for a team
- {doc}`../cli/host/index`: `otto host`, what every host answers, and what
  each host family supports
- {doc}`../cli/index`: every `otto` command, one page per verb
- {doc}`../configuration/index`: the project and {term}`lab` files every
  command reads
- {doc}`../extend/index`: extend otto with custom
  {term}`products <product>`, hosts, parsers, backends and library use
- {doc}`../cli/docker/use-cases`: Docker compose services as lab hosts
- {doc}`../developing/bed-case-study/index`: the checked-in project these
  pages' fragments come from
- {doc}`../api/index`: the full API reference
