# Options classes

*How-to guide.*

Add a flag of your own to your project's commands and read its value in your
code, such as where a product is installed. For several classes, verbs or the
errors, see {doc}`options-advanced`.

An **{term}`options class`** is a small Python class whose fields become
command-line flags. You declare it once, say which commands take its flags,
and read the values wherever your code needs them: in a product's install, a
host method, a test or an instruction.

This page follows one example from start to finish. Your product supports a
debug level, and you want `--debug-level 3` on the command line to reach the
function that installs the product on a host.

## A project-wide option

Declare the option once, as a field of an options class:

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin project-wide"
:end-before: "# doc: end project-wide"
```

Three things happen here:

- **The field becomes a flag.** `debug_level` becomes `--debug-level`:
  underscores turn into dashes. The `typer.Option(help=...)` is the flag's
  help text, and `= 0` is its default.
- **`@otto.options` makes the class a pydantic dataclass**, so every value is
  validated before your code sees it ([Validating fields](#validating-fields)).
- **`verbs=otto.EVERY_VERB` puts the flag on every command** that [accepts
  registered options](options-advanced.md#naming-commands): `otto run install`,
  `otto run status`, your own {term}`instructions <instruction>`, `otto test`,
  each `otto host` command, and commands added later. If one of them has a
  parameter of the same name, otto reports the clash
  ([two ways out](options-advanced.md#what-a-later-command-can-do-to-an-every-command-class)).
  A class can name only some commands instead
  ([Naming commands](options-advanced.md#naming-commands)).

```{include} ../examples/agent-skills/fragments/options-rule.md
```

- In a project made by `otto init`, the init module is
  `pylib/<name>_instructions/__init__.py`, where `<name>` is the project's name
  with dashes turned into underscores (`my-lab` gives `my_lab_instructions`).
  It already has a class `ProjectOptions` registered with
  `verbs=otto.EVERY_VERB` ({doc}`../cli/init`). Add the `debug_level` field
  to that `ProjectOptions`; do not write a new class. Then read
  `ProjectOptions` wherever this page says `Acme`.
- In a project you made by hand, the init module is the one named in the
  `init` list of `.otto/settings.toml` ({doc}`../configuration/settings`).
  Declare a class like `Acme` there.

Now the flag works on every command:

```console
$ otto run install --debug-level 3
$ otto host router1 install --debug-level 3
$ otto test --debug-level 3
```

`otto run install --help` lists it with its help text and default:

```text
│ --debug-level                                     <int>   Product debug log level.     │
│                                                           [default: 0]                 │
```

## Using it on the host

Read the value with `otto.get_options(Acme)`, since a product's hook has no
context in hand. Here the product `agent` is declared in `.otto/settings.toml`,
and its entry names a class, `Agent`, that passes the level to the installer:

```toml
[project]
lab_patterns = [".*"]   # required once a project declares [[products]]

[[products]]
name = "agent"
class = "my_lab_instructions.products:Agent"
artifact = "build/agent.tar.gz"
stage_dir = "/opt/agent"
check = "agent-status"
uninstall = "agent-uninstall"
```

Without `lab_patterns` in a `[project]` table, otto exits 1 at startup
({ref}`project-scope-required`; a generated project has it commented out).

`Agent` subclasses {class}`~otto.host.product.ShellProduct` and
replaces only `install`. Its `artifact` and `stage_dir` keys become the fields
`self.artifact` and `self.stage_dir`, both `Path`s. `install` gets the
staged file's path on the host from `await staged_path(self, host)`
({func}`~otto.host.staged_path`). That path is right even when the entry omits
`stage_dir` and the file lands in the host's login home, and it names the
file's final place when the entry sets {ref}`install_dir <install-dir-key>`.
Staging the artifact, `check` and `uninstall` come from the entry
({ref}`class-entries`; {doc}`defining-products-and-tools` walks through a whole
product). Put the class in a module of your own,
`pylib/my_lab_instructions/products.py` here, with these imports:

```python
import otto
from otto.host import Host, ShellProduct, staged_path
from otto.result import Result

from my_lab_instructions import Acme  # in a generated project: ProjectOptions
```

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
:lines: 1-7,9
```

otto imports `products.py` itself when it builds the entry, from the
project's `libs` directories ([`libs`](../configuration/settings.md#field-reference);
`libs = ["pylib"]` in a generated project). So the init module never imports
it, and must not: `products.py` imports `Acme` from the init module, so an
init module that imported it before defining `Acme` would fail to import.

otto runs a product's `install` hook under `otto run install`
(a {doc}`project instruction <project-instructions>` that otto provides; you do
not write it), and under `otto test` for a test marked
`@pytest.mark.ensure("installed")`
([the `ensure` marker](test-reference.md#declaring-lab-state-the-ensure-marker)).
The full list is in
[Which commands run which hook](options-advanced.md#which-commands-run-which-hook).

With the flag, each of these runs
`agent-install /opt/agent/agent.tar.gz --log-level 3` on the host:

```console
$ otto run install --debug-level 3
$ otto host router1 install --debug-level 3
$ otto test TestAgent --debug-level 3
```

The second installs the product on that one host. The third runs a test marked
`@pytest.mark.ensure("installed")` (the test below): the marker installs the
product before the test runs, with the value from the same command line. With
no flag, `debug_level` is `0`, the field's default.

### In a host method

The same read works in any code with no context in hand, such as a method
of your own host class ({doc}`../extend/custom-host-classes`), with these
imports:

```python
from dataclasses import dataclass

import otto
from otto.host import UnixHost
from otto.result import Result

from my_lab_instructions import Acme  # in a generated project: ProjectOptions
```

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin host-method"
:end-before: "# doc: end host-method"
```

### In a test or an instruction

In a test or an instruction, read with `ctx.options(Acme)` instead.
`ctx.options(Cls)` and `otto.get_options(Cls)` take the same options class and
return the same values: use `ctx.options` where you have `ctx`, and
`otto.get_options` where you do not.

In a test ({doc}`writing-tests`), with these imports:

```python
import pytest

from otto import OttoContext
from otto.lab import all_hosts

from my_lab_instructions import Acme  # in a generated project: ProjectOptions
```

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin test"
:end-before: "# doc: end test"
```

In an instruction ({doc}`writing-instructions`). An instruction exists only
once otto imports its module, so put it in the init module, or in another
module listed in `init`
([Defining an instruction](writing-instructions.md#defining-an-instruction)).
In the init module, `Acme` is already defined, so the instruction needs only
these:

```python
import logging

from otto import OttoContext
from otto.instructions import instruction
from otto.lab import all_hosts

logger = logging.getLogger(__name__)
```

In another module listed in `init`, also import `Acme` as the test does.
The instruction:

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin instruction"
:end-before: "# doc: end instruction"
```

```console
$ otto --lab bench1 run set-log-level --debug-level 3
```

`ctx.options` and `otto.get_options` return an `Acme`, so your editor knows
that `debug_level` is an `int`.

## An option for one instruction

A flag that only one command should take goes on a second class, registered
for that command alone. `verbs=["run install"]` gives `AcmeInstall`'s
`--channel` to `otto run install`, and to no other command:

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin one-instruction"
:end-before: "# doc: end one-instruction"
```

Put it in the init module beside `Acme`, and import it where you read it:

```python
# in a generated project: ProjectOptions, AcmeInstall
from my_lab_instructions import Acme, AcmeInstall
```

Then read it in the product's `install` the same way. The highlighted line
is the one this step adds to the class of the previous section:

```{literalinclude} ../examples/options/acme_options.py
:language: python
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
:emphasize-lines: 8
```

Both flags reach the installer:

```console
$ otto run install --debug-level 3 --channel beta
```

That runs `agent-install /opt/agent/agent.tar.gz --log-level 3 --channel beta`.
Any other command refuses `--channel` as an unknown option, and exits with
code 2:

```console
$ otto run status --channel beta
Usage: otto run status [OPTIONS]
Try 'otto run status -h' for help.
╭─ Error ────────────────────────────────────────────────────────────────────────────────╮
│ No such option: --channel                                                              │
╰────────────────────────────────────────────────────────────────────────────────────────╯
```

`install` also runs under other commands, such as `otto test` with the
`ensure` marker and `otto host router1 install`. Those commands have no
`--channel` flag, so there `otto.get_options(AcmeInstall).channel` is
`"stable"`, the field's default. A test under `otto test` reads the same
`"stable"` with `ctx.options(AcmeInstall).channel`. The rule behind both:
a class whose flags this command does not offer reads any value given for a
field of the same name, and its own defaults for the rest
([the name is the key](options-advanced.md#the-name-is-the-key)).
Why a hook should read classes that cover every command
it runs under is on the advanced page, in
[Which commands run which hook](options-advanced.md#which-commands-run-which-hook).
To offer `--channel` on `otto test` too, register the class with
`verbs=["run install", "test"]`.

(option-value-sources)=
## Where a value comes from

On a command that offers a class's flags, each field's value comes from the
first of these that gives one:

1. its flag on the command line;
2. an environment variable, when the field names one with
   `typer.Option(envvar=...)`;
3. the field's default.

A settings file cannot give a value to a flag you registered. To let a shell or
a CI job set `debug_level` without typing the flag, name a variable:

```python
from typing import Annotated

import typer

import otto


@otto.options(verbs=otto.EVERY_VERB)
class Acme:
    debug_level: Annotated[
        int, typer.Option(envvar="ACME_DEBUG", help="Product debug log level.")
    ] = 0
```

`ACME_DEBUG=3 otto run install` then runs as `--debug-level 3` does, and
`ACME_DEBUG=3 otto run install --debug-level 1` uses `1`:

```console
$ export ACME_DEBUG=3
$ otto run install                  # debug_level is 3
$ otto run install --debug-level 1  # the flag wins: debug_level is 1
```

The variable is read only where the flag is offered: a command the class does
not cover, or a run in which its project does not take part
([When a project is out of scope](options-advanced.md#when-a-project-is-out-of-scope)),
reads the default with the variable set. A class can also read a value given to
a field of the same name in another class
([The name is the key](options-advanced.md#the-name-is-the-key)), and a script or
a unit test gives values without a command line
([Setting values in a script or a unit test](options-advanced.md#setting-values-in-a-script-or-a-unit-test)).

## Validating fields

`@otto.options` makes the class a pydantic dataclass, so you can add
pydantic constraints with `Field(...)`. Here is the same `Acme` class with the
field's default `= 0` replaced, so `debug_level` must be 0 or more:

```python
from typing import Annotated

import typer
from pydantic import Field

import otto


@otto.options(verbs=otto.EVERY_VERB)
class Acme:
    debug_level: Annotated[int, typer.Option(help="Product debug log level.")] = Field(
        default=0, ge=0
    )
```

otto rejects a bad value before any test or instruction runs. It exits with
code 2 and names the field:

```console
$ otto run install --debug-level -1
╭─ Error ────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value: debug_level: Input should be greater than or equal to 0                 │
╰────────────────────────────────────────────────────────────────────────────────────────╯
$ echo $?
2
```

Other pydantic constraints work the same way, such as `Field(gt=0, le=10)`
for a range or `Field(pattern=r"^v\d+$")` for the shape of a string. A dry
run (`otto -n run ...`) checks the values the same way; see
{doc}`../cli/dry-run`.

## Going further

- {doc}`options-advanced`: how a class is registered, which commands an
  entry of `verbs=` names, where a value comes from, what happens to a
  project's flags when it is out of scope, setting values from a script or a
  unit test, and the errors.
- {doc}`writing-tests` and {doc}`writing-instructions`: the test and
  instruction guides.
