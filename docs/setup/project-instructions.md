# Project instructions: the rules

*Reference.*

The rules for a project's `ProjectActions` subclass: which rung of the
override ladder a change belongs on, how a {term}`project instruction` is declared,
and the error a {term}`standalone instruction` of the same name gets. Customizing one
step by step is {doc}`customizing-project-instructions`.

## The override ladder

Three rungs, and the question they each answer:

| Rung | Answers | Subclass |
| ---- | ------- | -------- |
| `Product` / `DevTool` | How does *this artifact* install on a host? | a kind's class, such as `ShellProduct`, `KmodProduct` or `ShellTool` ({ref}`class-entries`); `Product`, `DevTool` |
| Host class | How does *this family of machines* do it? | `UnixHost`, `EmbeddedHost`, … |
| `ProjectActions` | What does *this project* do to the whole lab? | `ProjectActions` |

Climb only as far as the question goes. A product that installs with a
different command is a `Product` override; a host family whose debug logs come
out of journald overrides `get_debug_logs`; a project that must push a license
before anything installs overrides `ProjectActions.install`.

Register the subclass from a module listed in your settings file's `init`
field — that import is what attributes the class to its project:

```python
# pylib/widget_instructions/__init__.py  (listed in .otto/settings.toml [init])
from pathlib import Path

from otto.instructions import instruction
from otto.project import InstallOptions, ProjectActions, register_project_actions
from otto.result import Result
from otto import Status


@register_project_actions
class WidgetActions(ProjectActions):
    """Widget's lab lifecycle: the defaults, plus a license every host needs."""

    @instruction(options=InstallOptions)
    async def install(self, opts: InstallOptions) -> Result:
        pushed = await self._push_license()
        if not pushed.is_ok:
            return pushed
        return await super().install(opts)

    async def _push_license(self) -> Result:
        for host in self.ctx.all_hosts():
            result = await host.put(Path("licenses/widget.lic"), Path("/etc/widget"))
            if not result.is_ok:
                return result
        return Result(status=Status.Success)
```

`install` is a **project instruction**, so the override is a decorated method
and it carries an {term}`options class` — otto's own here, since this project adds no flag
of its own. [Project instructions](#project-instructions) below is the full
declaration; `options=` and what a project may and may not restate are its
subject.

Two things that example relies on:

- **`super()` keeps every default.** Override the one method that needs
  changing and call up for the rest; a subclass may also mix custom sequencing
  with the per-host verbs (`await host.install()` for chosen hosts) — nothing in
  the defaults is privileged. `self.products()` says which of the project's
  products land on which hosts, so a body can choose those hosts
  ([Which of my products go on which hosts](customizing-project-instructions.md#which-of-my-products-go-on-which-hosts)).
- **`self.project` and `self.ctx` are provided.** `self.project.name` is the owner
  scope, and `self.ctx` is this project's *view* of the live context —
  `self.ctx.all_hosts()` and `self.ctx.do_for_all_hosts(...)` are the fleet and
  its dispatch, already bounded to this project's {term}`fleet of interest` and already
  supplying `owner=` to the host verb. Subclass code spells neither. To
  dispatch a host verb that takes no owner, pass
  `self.ctx.do_for_all_hosts(verb, with_owner=False)`.

```{important}
**Let `actions_for` build it.** `otto.project.actions_for(project=project, ctx=ctx)` is what
hands the instance `ctx.for_project(name=project.name)` — the view that both bounds the
fleet and supplies the `owner=`. Constructing `ProjectActions(project=project, ctx=ctx)` by
hand with a plain `OttoContext` raises `TypeError`.
```

**One actions class per project.** `register_project_actions` keys the class by
the project whose init import registers it, and refuses a call made anywhere
else. Registering a second class for the same project is refused unless the call
passes `overwrite=True`, which replaces the class and every body it declared:
a name the new class no longer declares loses that project's body, and when that
project was the name's first declarer, the walk shape
([Project instructions](#project-instructions)) comes from the next declarer
instead. Different projects each registering their own is the
intended composition, not a collision. A project that registers nothing gets
`ProjectActions` itself.

Some things are *not* per-project, and the defaults refuse them: **debug logs**
and **{term}`toolchain tools <toolchain tool>`** belong to a host, not to a project, and **impairments and
{term}`tunnels <tunnel>`** belong to the lab. All of them are performed once, by the layer
above the project walk.

## Project instructions

A **standalone instruction** is `@instruction`
on a free function, one body, belonging to one project, its own `otto run`
subcommand ({doc}`writing-instructions`). A **project instruction** is the other kind — `@instruction` on a
`ProjectActions` method. One name, one walk across the lab's projects, and one
body *per project*; `otto run <name>` runs every applicable project's body in
dependency order.

otto's seven defaults — `install`, `uninstall`, `cleanup`, `get-logs`,
`install-tools`, `uninstall-tools` and `status` — are project instructions otto declares on
`ProjectActions` itself, before any project's {term}`init module` is imported. A project
overrides one, or adds a project instruction of its own, by the same decorator:

```python
from typing import Annotated

import typer

from otto import options
from otto.instructions import instruction
from otto.project import InstallOptions, ProjectActions, register_project_actions
from otto.result import Result


@options
class WidgetInstallOpts(InstallOptions):  # MUST inherit the first-party class
    channel: Annotated[str, typer.Option(help="Firmware release channel.")] = "stable"


@register_project_actions
class WidgetActions(ProjectActions):
    @instruction(options=WidgetInstallOpts)  # overrides a first-party body
    async def install(self, opts: WidgetInstallOpts) -> Result:
        """Install widget's products, pinning the firmware channel."""
        return await super().install(opts)
```

A project instruction of a new name, with the walk keywords its first
declaration sets, is worked through in
[A new project instruction](customizing-project-instructions.md#a-new-project-instruction).

What the decorator on a method does differently:

- It registers into the **project-instruction table** under the name, instead
  of building a standalone Typer command. On a free function it builds that
  standalone command.
- The body is project-scoped through `self.ctx` and `self.project`, so nothing is
  handed to it beyond its options.
- The walk-shape keywords are fixed by the **first** declaration of the name
  (the table below).

Three rules govern an override of one of the seven:

- **The options class must be, or inherit, the first-party class for that name.**
  `InstallOptions`,
  `UninstallOptions`,
  `CleanupOptions`,
  `GetLogsOptions`,
  `InstallToolsOptions`,
  `UninstallToolsOptions` and
  `StatusOptions` are exported from
  `otto.project` for exactly this. An override whose class does not inherit
  the right one is refused at registration, naming the project, the instruction
  and the class it must inherit.
- **Each body receives its own class**, constructed from the parsed flags its
  class declares and validated by pydantic. A body never sees another project's
  fields, so its type annotation is exact.
- **The lab-wide steps read the same instance.** `--debug-logs`,
  `--reset-impairments` and `--remove-tunnels` are fields on otto's options
  class, so a project's `CleanupOpts(CleanupOptions)` carries them by
  inheritance and the orchestrator reads them off the project's instance. The CLI
  and a converge cannot disagree about them.

Two of otto's bodies call another one — `cleanup`'s product half calls
`uninstall`, and `is_uninstalled()` probes `status` — and **your override is
what runs**, handed an instance of your own options class. Otto rebuilds the
instance it was holding as that class by the same declaring-class rule: fields
you share with otto's class arrive (`otto run cleanup --no-product-logs`
reaches your `uninstall` body's `product_logs`), and the fields you added take
their defaults.

A field you added with **no default** is the one shape that cannot work:
`cleanup` holds a `CleanupOptions` and `is_uninstalled()` holds nothing at all,
so there is no value to pass and none to fall back on. Otto refuses it by name
— the class, the field and the method to override. Give the field a default,
or override `cleanup` / `is_uninstalled` as well and call your own body from
there.

An override supplies `options=` and a body; it does **not** need to restate the
walk shape: for otto's seven, otto fixed those six keywords first. A project that restates one
with the same value is accepted; a project that restates one with a **different**
value fails at init, naming the keyword:

| Keyword | What it fixes |
| ------- | ------------- |
| `walk` | `"forward"` (a dependency before its dependents) or `"reverse"` (the order a teardown wants). |
| `continue_on_failure` | `True` attempts every project and reports the first failure seen; `False` stops the walk at the first failing project. |
| `require_dependencies` | `True` refuses to start when a kept project's required dependency was dropped by the loaded lab; `False` walks whatever is present. |
| `combine_results` | Folds `{project name: that body's return}` into the instruction's single return value; the default reports the first failure, else the first decline (a step that answered `Skipped`), with the project name stamped into the message. |
| `render` | Turns that combined value into what the command prints and exits on; `None` leaves the leaf's ordinary handling in place. |
| `dry_run_preview` | `True` makes `otto -n run <name>` print the plan of what the instruction would do before the dry-run block ({ref}`the lab-level verbs <dry-run-lab-verbs>`). Honoured only for `install`, `uninstall`, `cleanup`, `install-tools` and `uninstall-tools`, otto's own; declaring it on any other name is refused at init. |

A project declaring a name otto has never heard of *is* the first declaration, so
it sets all six, and a second project declaring the same name inherits them.
Its options class has no first-party base to inherit.

`otto run <name>` exposes the union of every registered body's fields. Which fields merge into one flag, what a
cross-project collision looks like, and where a shared base class belongs are in
[One command, every project's flags](../cli/run/defaults.md#one-command-every-projects-flags).

## The collision error

A **standalone** instruction may not take a project instruction's name — any of
them, otto's seven and a project's own alike. Otto refuses it while that project's init
modules are being imported:

```text
project 'widget' defines instruction 'install', which is a project instruction.
Override lab behavior by declaring the method on a ProjectActions subclass
instead, or rename the instruction. See
https://otto-sh.readthedocs.io/en/stable/cli/run/defaults.html#the-four-surfaces-and-the-one-override-point
```

A **method** declaration of the same name is the sanctioned override and passes;
it is the shape the section above shows.

If you are upgrading a project that already has an `install` instruction, the
migration is one of two moves:

1. **It really is your project's install.** Declare it as a method with
   `@instruction(options=...)` on your `ProjectActions` subclass, inheriting
   `InstallOptions`, and delete the standalone
   instruction. Every surface — the command, scripts, tests, the `installed`
   ensure step — picks the change up at once.
2. **It is unrelated** (`install` meaning something else entirely). Rename it;
   `otto run install-firmware` collides with nothing.
