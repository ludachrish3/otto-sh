# Customizing project instructions

*How-to guide.*

Replace your project's body for one of the commands every project shares, such
as `install`, and give that command flags of its own. To add a command that
belongs to your project alone, see {doc}`writing-instructions`.

The seven commands every project gets for free — `install`,
`uninstall`, `cleanup`, `get-logs`, `install-tools`, `uninstall-tools` and
`status` — are **project instructions**: each is one name with one fixed walk
across the lab's projects, and **one body per project**. otto declares all
seven and writes the
default body for each.

That is the difference from a **{term}`standalone instruction`** (the `@instruction`
on a plain async function that {doc}`writing-instructions` opens
with): a standalone instruction has one body, belongs to one project, and is its
own command. A project instruction is shared, and every project that has a body
for it runs in dependency order under the one command.

## One override point

A project customizes a project instruction by declaring a method on a
`ProjectActions` subclass and registering that subclass — never by defining a
standalone instruction named `install`. otto refuses that one at startup,
naming the project, the {term}`instruction` and the guide page that spells the override
out ({doc}`../cli/run/defaults`); the message and the two
ways to migrate an existing `install` instruction are in
[The collision error](project-instructions.md#the-collision-error).

`otto run install`, a script calling `await otto.project.install()`, and a
test marked `@pytest.mark.ensure("installed")` all run the same bodies.

(which-do-i-change)=

## Which do I change?

Most install changes do not need an override. Pick the row that matches the
change; each links to its own page:

| You want to | Change | Where |
| --- | --- | --- |
| Run a different install command on some hosts | Several `[[products]]` entries with one `name`, each with its own `match` | {ref}`several-products` |
| Pass a value that differs per host (lab metadata, say) to a product's install | A `class` entry: a `ShellProduct` subclass that overrides `install(self, host)` | [When a command string is not enough](defining-products-and-tools.md#when-a-command-string-is-not-enough) |
| Add a step to what a `kmod`, `docker_image`, `embedded` or dev-tool kind does | A `class` entry: a subclass of that kind's class | {ref}`class-entries` |
| Install a different build under `--field` than under `--debug` | A `variant` key on each entry | {ref}`product-variants` |
| Give each host a computed set of products (one per version in its metadata, say) | A {term}`provider` | {doc}`../extend/product-providers` |
| Build a different product per host from one entry | A custom {term}`kind` | {ref}`custom-kinds` |
| Let the user pass a value that a product's install reads | An {term}`options class` registered for the command | [A flag of your own](#a-flag-of-your-own) |
| Change the lab-wide flow: a step before or after every product, a record for the whole run | A `ProjectActions.install` override that calls `super()`; `otto host <id> install` does not run it | [Changing what the action does](#changing-what-the-action-does) |

A change to how a product installs on a host belongs on the product, not in
the {term}`action`: `otto host <id> install` and a script's `await host.install()`
install a host's products directly and never run the project's `install`
body, so only code on the product reaches every way of installing. The action
is for what happens once per run, for the project's hosts.

## A flag of your own

A flag for one of the seven is an options class registered for that command,
read wherever it is needed. No override is involved:

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin one-instruction"
:end-before: "# doc: end one-instruction"
```

`otto run install --channel beta` then reaches every product hook that reads
`otto.get_options(AcmeInstall)`, such as the product's `install`, and a
`ProjectActions.install` override that reads `self.ctx.options(AcmeInstall)`
([An option for one instruction](options-classes.md#an-option-for-one-instruction)
walks it through). The entry `"run install"` keeps the flag off every other
command; [Naming commands](options-advanced.md#naming-commands) has the
other entries.

## Changing what the action does

When the action itself must do different work, the project overrides its
body. The worked example's project ({doc}`../developing/bed-case-study/index`)
installs an agent, and records which release channel goes on every host before
it installs. The channel is a flag of its own, as in the section above; the
body takes **the first-party options class** for that instruction and reads
the channel where it needs it:

```{literalinclude} ../examples/getting-started/libs/gs_example/actions.py
:language: python
:start-after: "# doc: begin actions"
:end-before: "# doc: end actions"
```

The channel write sits in the action, not on the product: it writes the same
value on every host, chosen once for the run, before any product installs, and
the agent's install never reads it. `otto host <id> install` passing it over
loses nothing the agent needs
([Which do I change?](#which-do-i-change)).

Three things that code relies on:

- **The options class must be, or inherit, `InstallOptions`** — the first-party
  class for this instruction, exported from `otto.project` along with one for
  each of the other six. otto refuses an override whose class does not; the rule,
  and what each body then receives, is in [Project
  instructions](project-instructions.md#project-instructions).
- **`super()` keeps the default behavior.** The body above does its own work
  and then calls up; otto's body reads only the fields otto declared. For
  `install`, `uninstall` and `cleanup`, `super()` runs the whole phased walk
  once, with the `install_order` waves ({ref}`install-waves`). A body that
  walks the hosts itself gets no ordering across hosts ({ref}`install-waves`).
- **`self.ctx` is this project's view of the lab** — `self.ctx.all_hosts()` is
  already narrowed to the hosts this project declared an interest in, and already
  scoped to this project's products.

### Which of my products go on which hosts

A body that installs only some products, or only on some hosts, starts from
`self.products()`. It returns an {class}`~otto.host.OwnedItems`: this project's
products host by host, in fleet order. Those are the same hosts and products the
default body acts on. It never contacts a host. `self.dev_tools()` returns the
same view of the project's dev tools.

```python
owned = self.products()
for host, products in owned.items():  # every fleet host carrying one of ours
    ...
agent_hosts = owned.hosts_for("agent")  # product -> hosts
names = owned.names()  # every product name, first seen first
mine = owned.for_host("router1")  # host (or its id) -> products
```

It is a snapshot of the fleet as listed when you ask. Two cases differ from
what the default body does:

- A host that a `creates_hosts` product brings up during install is not in a
  view taken before that install; the default install lists the fleet again
  after the creating phase, so ask again after it.
- A container whose stack is stopped is listed, though the default bodies pass
  it over.

Outside an override, `host.owned_products(owner="widget")` returns the same
answer for one host. On the command line, `otto -l <lab> --list-products`
prints the table, and `otto -n run install` previews each step.

`otto run install --help` now shows otto's two flags and the new one side by
side:

```{literalinclude} ../examples/captures/run-install-help.txt
:language: text
```

## Sharing a flag across projects

`otto run install` shows the **union** of the flags of every project that takes
part, so two projects that both override `install` both add to one command. Two
projects wanting the *same* flag must inherit it from one shared base class —
otherwise `otto run install` refuses the pair when both take part — and that base
belongs in a project they **require**
or in a library package, never in an optional one. The rule and the error are in
[One command, every project's flags](../cli/run/defaults.md#one-command-every-projects-flags).

## A new project instruction

A project is not limited to otto's seven. Declaring a method otto has no name for
adds a project instruction of its own — and because it is the first
declaration of that name, it sets the walk shape every later declaration
inherits:

```python
from typing import Annotated

import typer

from otto import Status, options
from otto.instructions import instruction
from otto.project import ProjectActions, register_project_actions
from otto.result import Result


@options
class DeployOpts:
    build: Annotated[str, typer.Option(help="Build to deploy.")] = "latest"


@register_project_actions
class BedActions(ProjectActions):  # one registered class per project -- the same one as above
    @instruction(
        options=DeployOpts,
        walk="forward",
        continue_on_failure=False,
        require_dependencies=True,
        help="Deploy the build to every project's fleet, dependencies first.",
    )
    async def deploy(self, opts: DeployOpts) -> Result:
        """Deploy this project's build."""
        ...  # your work, opts.build in hand
        return Result(status=Status.Success)
```

`otto run deploy` now exists, walks every project that has a `deploy` body in
dependency order, and stops at the first failure. A second project declaring
`deploy` supplies its own body and its own options class, and **may not change
the walk keywords** (restating the same value is accepted) — the first
declaration fixed them, so a project can never
reshape otto's own seven, which otto declared first. A project's own new instruction has no
first-party class to inherit, so `DeployOpts` above inherits nothing.

## Tests run the same bodies

A test marked `@pytest.mark.ensure("installed")` converges the lab through the
same `install` bodies before it runs:

```python
import pytest


@pytest.mark.ensure("installed")
class TestAgent:
    async def test_agent_answers(self) -> None: ...
```

`otto test` has no `--channel`, so under `otto test` the body reads the class's
default, `"stable"`, and records that channel. How to set it from `otto test` as
well is in
[Which flags reach an install body under `otto test`](options-advanced.md#which-flags-reach-an-install-body-under-otto-test).

`--channel` is this project's own flag, not otto's product {term}`variant`. The variant
is the root `--field`/`--debug` flag ({ref}`product-variants`), and it reaches
`otto test` with no registration: `otto --field test` installs the field entries
for every `ensure("installed")` test.

The test side of the marker is in
[Declaring lab state](test-reference.md#declaring-lab-state-the-ensure-marker);
the declaration rules on this page have their home in
{doc}`project-instructions`,
and the composition rules in {doc}`../cli/run/defaults`.
