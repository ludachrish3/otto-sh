# Option values reach every body, hook and helper: design

**Status:** approved by the owner on 2026-11-25, with the two recommendations of §13 (items 12
and 13). Reviewed to zero open important findings by two independent reviewers (Astra and a
fresh Fable, four rounds each, the second a cross-review) on 2026-11-24, after a builder check;
§14 records them. Amended on 2026-11-25 by the owner's ruling that there is an entry meaning
every command, that any command can declare it accepts registered options, and that a project
out of scope offers no flags (§5.4, §13 items 14 to 19); the amendment touches stages 2 and 3
only. The owner ruled its one open point, the default of the declaration, the same day (§13
item 16). A third review pass of the amendment that day left eleven findings; §14 lists them.
The owner ruled the two that were his on 2026-11-26 (§13 items 20 and 21). The other nine, and
the minor ones, were checked against the code and the scoping design and folded into the text
on 2026-11-26 (§14 says where each went); one half of finding 2, a mistyped lab name, went to
the owner as §13 item 24. Two independent reviewers read the fold the same day, and their findings
are applied (§14, "Review of the fold"). The decisions no proposal dictated are §13 items 22
to 29; the owner accepted them on 2026-11-26, and ruled item 24 the same day: an unknown
lab is reported in place of `No such option`, checked only once the parse has failed.
Stage 1 is built and merged; nothing in the fold changes it.
**Issue:** #1331.
**Amends:** `2026-09-26-plain-pytest-tests-and-verb-options-design.md` §4.1 (the verb
vocabulary), §4.3 and §4.4 (construction and the errors `ctx.options` raises), §5.4 (what
`run_tests` builds for a class it was not given) and its `ensure` paragraph. §12 lists them.

## 1. Intent

A project declares its options once, as a class, and registers it for `otto run` and
`otto test`. The flags then appear on the command line. That is the easy half. The value does
not arrive where the work is done:

- A project-action body (`install`, `uninstall`, `status`, ...) is handed only its own options
  class. To see a project-wide value the project writes one subclass per action, inherits
  otto's class for that action, and overrides the body.
- A host method and a product hook (`install(self, host)`, `uninstall`, `is_installed`) are
  handed no options at all.
- The one way down is `otto.get_context().options(Cls)`, which nobody is told about, and which
  fails on two of the four ways a hook can be reached.

The owner's example (2026-11-24): a product supports a debug level. `--debug-level 3` on the
command line must reach the function that installs the product on a host, so it can start the
product's logging at that level. Today that takes a registered class, a per-action subclass,
a body override, and a lookup that raises under `otto host <id> install`.

After this lands a project writes its options classes and nothing else. Any body, hook or
helper asks for a class by name and receives this invocation's instance, typed, so the editor
completes its fields and a type checker catches a wrong one. Where a class's flags are offered
is a list on the class.

## 2. What exists today

Verified on the released 0.20.0 in a scratch project made by `otto init --all`, with one class
registered for `run` and `test` (`ProjectOptions.message`), one for `run` only (`RunOnly`), and a
product whose hooks print what they can read. The code on `main` (f3b7bd70c) has the same shape.

| Where | Behaviour |
| --- | --- |
| `otto run install --help` | Shows `--message` beside `--ensure` and `--recover-partial`. |
| An `install` body's `opts` | A plain `InstallOptions`; it has no `message`. |
| `self.ctx.options(ProjectOptions)` in the body | Returns the parsed value. |
| A product hook under `otto run install` or `otto run status` | Is passed nothing; `otto.get_context().options(ProjectOptions)` returns the parsed value. |
| The same hook under `otto test` with an `ensure("installed")` marker | `ProjectOptions` arrives; `RunOnly` raises `OptionsNotAvailableError: RunOnly is registered for run, not test`. |
| The same hook under `otto host <id> install` | Both classes raise `no verb's options are bound in this context`. The command's flags are `--stage-only` and `--owner` only. |

What a type checker (`ty` 0.0.95) sees, for a sample class with one field `variant: str`:

| Read site | Type | A misspelled field |
| --- | --- | --- |
| `otto.get_context().options(Sample)` | `Sample`; `.variant` is `str` | reported |
| `self.ctx.options(Sample)` in a `ProjectActions` body | `Any` | missed |
| `ctx.options(Sample)` in a test whose `ctx` parameter has no annotation | `Unknown` | missed |

The second row is `ProjectContextView.__getattr__`, which forwards every attribute it does not
define and so returns `Any`. The third is the shape the guides show.

How the pieces work today, for the builder:

- `otto.params.OPTIONS` records each registered class with its verbs (`run`, `test`).
  `verb_option_classes(verb)` resolves them; `merge_option_params` merges their fields into one
  command's flags, one flag per field by declaring class, and refuses the same name from two
  unrelated classes **on one command**.
- `OttoContext.bind_verb_options(verb=, kwargs=)` builds every class registered for the verb
  from the parsed flags and keeps the flat parsed values on the context object.
  `OttoContext.options(cls)` returns a built instance or raises one of four
  `OptionsNotAvailableError` cases.
- **Two matching rules exist side by side.** On the command line the flag *name* is the key:
  `OptionsSource.from_kwargs` gives a class every parsed flag whose name it has a field for.
  `docs/cli/run/defaults.md` documents this ("On the command line the flag NAME is the key"),
  and `install --ensure` relies on it to pass install's flags to the `status` probe and the
  recovery `uninstall`. A library caller that hands in an *instance* is matched by declaring
  class instead (`OptionsSource.from_instance`, `shared_field_values`). One input therefore
  behaves differently from two entry points.
- `otto.project.actions._options_for` rebuilds an instance as another body's class when one of
  otto's bodies calls another. `cleanup` first builds
  `UninstallOptions(product_logs=opts.product_logs)` by hand, because `CleanupOptions` and
  `UninstallOptions` each declare their own `product_logs` and the instance path would not
  carry it.
- The sequence "split the command's own fields from the registered ones, bind, validate, finish
  a dry run" is written three times: `otto.cli.invoke` (standalone instructions and
  `@cli_command(options=...)`), `otto.cli.run._project_leaf`, and `otto.cli.test`.
- A standalone instruction receives a registered class as a parameter when the parameter is
  annotated with it (`otto.instructions.bind_handler_kwargs`).
- `otto host <id> <command>` is built from a host method's signature (`otto.cli.expose`,
  `otto.cli.param_synth`), per host class. It binds no options, and under `-n` it stops before
  its leaf runs. Host classes are registered as lazy references, so their commands are known
  only once a class is imported.
- `OttoContext.bind_verb_options`, `verb_binding_preserved` and `verb_option_source` are in the
  public-API snapshot. Binding writes the context object and a read reads it, so two
  independent contexts bound to different values each read back their own.
  `otto.params.OptionsSource` is not in the snapshot, but projects meet it: it is in the `opts=`
  annotations of `otto.project` and is the second argument of a project's `render=` callback.
- Typer hands a command every flag, an unset one as its default, so the flat parsed values
  cannot tell "the user typed it" from "it was left alone".

## 3. Goals, non-goals, anti-goals

**Goals**

1. A registered options class can be read from any code otto runs: a test, a fixture, an
   instruction, a project-action body, a host method, a product or dev-tool hook, and any
   helper they call.
2. The read is typed. An editor completes the fields, and a type checker reports a field that
   does not exist or is used as the wrong type.
3. The read never fails because of which command is running or how a class was registered.
4. A project that wants a flag on one of otto's own commands (`otto run install`,
   `otto host <id> install`) declares a class and names the command. It writes no
   `ProjectActions` subclass and inherits nothing.
5. A class says where its flags are offered: every command, a whole command group, or single
   commands. A project that wants its options everywhere says so once and never lists commands,
   and a command otto or a plugin adds later is covered without the project changing anything.
6. No public name is removed, and every registration, instruction and test a project has
   written keeps working. The behaviour that changes is listed in §6.

**Non-goals**

- Values that differ per host within one invocation. One invocation has one value per flag.
  (The owner confirmed on 2026-11-24 that "host-specific" means the value reaching host
  functions, not a value per host.)
- Offering registered flags on commands that do not use the lab (settings, schema, completion
  and the like), unless such a command asks for them. Code that runs under one can still read
  every class and receives its defaults. Which commands accept registered flags is declared
  where each command is registered (§5.4), so it can change for one command without changing
  a project's registrations.
- Typing the rest of `ProjectContextView`. Only `options` is typed here.
- Changing what `@instruction(options=...)` or plain instruction parameters do.

**Anti-goals**

- A class otto assembles at runtime and hands to a body. No editor or type checker can see it,
  which defeats goal 2.
- A generated stub file or any other build step the user has to run or keep fresh.
- A second mechanism beside the existing registry. There is one registry, one flag merge, one
  function that builds a class from an invocation's values, one leaf sequence.

## 4. Approaches considered

**A. One typed lookup that always answers (chosen).** Any code asks for a class and receives
this invocation's instance: `otto.get_options(Acme)`. otto keeps one set of option values per
invocation and builds any options class from it. No signature changes; it works at any depth;
the result is typed because the caller names a class it imported. The cost is that a function's
dependence on an option does not show in its signature. §5.7 gives tests and scripts a way to
set values, which answers the testability half of that cost.

**B. otto passes the class as a typed parameter.** The rule standalone instructions already
have, extended to project-action bodies and product hooks. It is explicit. It was rejected as
the mechanism because every override would then differ from its base signature (a type checker
reports that, and `super().install(opts)` no longer lines up), and because `host.install()`
sits between a body and a product hook and is also called directly from tests, scripts and
`otto host`: every layer would have to inspect signatures and forward. `ProjectContextView`
already documents why it refuses to sniff signatures. Helpers below the hook would still need
the value threaded by hand.

**C. Declare the class once on the actions or product class.**
`class BedActions(ProjectActions[Acme])` gives a typed `self.options` in every body. It reads
well. It was rejected because a product is built at lab load, long before flags are parsed, so
`self.options` has to be approach A underneath; because it allows one class per actions class
and so forces the user to write a combined class by inheritance, which is the boilerplate this
work removes; and because it is a second mechanism. It can be added over A later if the lookup
reads too noisily.

**Combining the layers into one object** was the owner's first picture (2026-11-24). It is not
possible with goal 2: Python has no type for "these two classes merged", and neither `ty` nor
pyright can be taught one. The owner accepted naming the class at the point of use instead.

**Where a class applies** had two candidates: areas only (tests, instructions, project actions,
host commands), or areas and single commands in one list. The owner chose the second on
2026-11-24, because it lets a flag for one command be declared the same way as a project-wide
one.

**What identifies a value** had two candidates, and round 1 changed the draft's answer.

- *The declaring class and the field name.* Draft 1 chose this. Two unrelated classes that both
  spell `variant` would have two values. It is the safer rule, but it contradicts the
  documented command-line rule, breaks `install --ensure` passing a project's flag to its own
  `uninstall` and `status` classes, forces `cleanup` to keep translating `product_logs` by hand,
  and makes a shared base class (inheritance) the only way for two classes to share a flag.
- *The flag name (chosen; both reviewers chose it in round 2, one reversing its round-1
  view).* One name has one value in an invocation, and any class with a field of that name
  reads it. This is the rule the command line already has and documents; it is extended to the
  instance path and to the lookup. Sharing a flag between two classes needs no base class. The
  cost is the one `defaults.md` already states, now workspace-wide: give a field the same name
  in two classes only when it means the same thing. Two unrelated classes that spell one name
  on the *same command* are still refused, as today (body classes at startup, registered
  classes when the command is built; stage 2 moves the body-class check to where the command
  is built, §5.4).

  Round 2 found the sharp edge of this choice: otto's own classes use plain names (`dev`,
  `full`, `ensure`, `toolchain`), and Typer passes every unset flag as its default. If defaults
  were shared by name, a project's unrelated `dev: bool = False`, read in a hook under
  `otto run install-tools`, would read otto's default `True`. So **only a value someone gave is
  shared**: a flag typed on the command line, or a field of an instance handed in. An unset
  flag's default is shared with nobody (§5.2).

## 5. Design

### 5.1 What the user writes

The common case, which is what the main documentation page shows (§8):

```python
@otto.options(verbs=["run", "test"])
class Acme:
    debug_level: Annotated[int, typer.Option(help="Product debug log level.")] = 0


class Agent(Product):
    async def install(self, host: Host) -> Result:
        level = otto.get_options(Acme).debug_level
        return await host.run(f"agent-install --log-level {level}")
```

`otto run install --debug-level 3` and `otto test TestAgent --debug-level 3` (with an
`ensure("installed")` marker) both reach `Agent.install` with 3. No `ProjectActions` subclass,
no class that inherits `InstallOptions`, no override.

From stage 3, when the constant arrives together with flags on host commands (§10), the main
page's class is registered for every command instead, which is what "these are my project's
options" means:

```python
@otto.options(verbs=otto.EVERY_VERB)
class Acme:
    debug_level: Annotated[int, typer.Option(help="Product debug log level.")] = 0
```

`otto host router1 install --debug-level 3` then reaches the same hook too, and so does a
lab-bound command a plugin adds next year (§5.4 says which commands accept registered
options). `verbs=["run", "test"]` keeps its meaning.

A flag for one instruction is a second class, read the same way; this too is on the main page:

```python
@otto.options(verbs=["run install"])
class AcmeInstall:
    variant: Annotated[str, typer.Option(help="Build variant.")] = "field"
```

The fuller case, on the advanced page, also offers the flags on a host command:

```python
@otto.options(verbs=["test", "run", "host install"])
class Acme:
    debug_level: Annotated[int, typer.Option(help="Product debug log level.")] = 0


@otto.options(verbs=["run install", "host install"])
class AcmeInstall:
    variant: Annotated[str, typer.Option(help="Build variant.")] = "field"
```

- `otto host router1 install --debug-level 3 --variant debug` reaches the same hook with the
  same values.
- `otto run status` has `--debug-level` and no `--variant`; a hook that reads `AcmeInstall`
  there receives `variant="field"`.

### 5.2 One set of option values per invocation

An invocation has one set of option values: for each name, the value someone gave it. The name
is the Python field name, which is also the key of the parsed flag; a flag's long or short
spelling maps to it. A name with no entry has no value, and each class that has a field of that
name uses its own default.

**What enters the set.**

1. **Flags the user gave.** Every command that offers registered flags records, before any body
   runs, which of its flags were given. "Given" is what the parser reports: any source other
   than the default, so a typed flag, an environment variable or a prompt answer, and a typed
   value that happens to equal the default. An unset flag is not given (§4).
   `OttoContext.bind_verb_options`, and a command function called with no parser context, pass
   values directly, and everything they pass counts as given.
2. **Instances handed to a library entry point.** `run_instruction(ctx, name=..., opts=[...])`,
   `run_tests(..., options=[...])` and the `otto.project` functions (`install(opts=...)`, ...)
   lay the instances they are given over the set for the duration of the call.
3. **An explicit block** (§5.7).

Only fields of options classes enter. A standalone instruction's plain parameters, `otto test`'s
own flags (`--iterations`, `--cov`, ...), a host method's parameters and the `otto host` group's
options never do: one projection, "the fields of the classes this command offers", is applied on
every path in. For each name the set also remembers which class supplied it, for error messages
only.

**Matching and building.**

- **The name is the key**, on every path (§4). What is stored is the value as given: a parsed
  flag is the raw input, an instance's attribute is that class's validated value. Each class
  validates its own instance when it is built, so a class whose validator rewrites a value can
  hand a same-named reader a different value on the command line than through an instance.
  That is stated in the guide; it is not engineered away.
- **A class the command offers is built from everything the command parsed, as today.** Its
  instance is prepared once, before any body (§5.5), and travels with the recorded flags; it is
  not a layer, and its unset fields are not "given" to anyone. **Any other class takes only the
  names that were given**, and its own default for the rest.
- **`OptionsSource` stays a snapshot with no side effects.** Its `kwargs` still hold every
  parsed flag, so a project's `render=` callback that reads them keeps working; it also knows
  which were given, and `build()` hands a class it was not prepared for only those.
  `from_instance` matches by name, where it matched by declaring class, so the two entry points
  agree. An entry point works out the values in force, builds its bodies from a snapshot of
  them, and holds the layer for the duration of the call. The lookup builds from the recorded
  flags and the layers. These are the only two builders, and both end in `build_options`.
- **A class that cannot take a value says where it came from.** When a name reaches a class
  whose field rejects it, the `OptionsValidationError` names the class being built, the field,
  and the class that supplied the value.

**Layers.**

- **A caller's layer is whole instances.** Handing in `Acme(other=1)` sets every field of
  `Acme`, the ones left at their defaults included: a dataclass cannot tell the two apart. A
  caller that wants to change one field of the current values writes
  `dataclasses.replace(otto.get_options(Acme), other=1)`.
- **An instance handed in is the instance read back.** In its layer, a read of that class
  returns that object, not a rebuilt copy, so an instruction's parameter and the lookup hold
  one object, as `bind_handler_kwargs` promises today. Other classes are built from the fields.
- **Instances handed in together must agree** on a name they share, as
  `flatten_option_instances` requires today (`ValueError`). An inner layer overrides an outer
  one.
- **Layers add.** An inner call sees its own values over the outer ones, and the outer set is
  back when it returns, also on an exception or a cancellation. A name the inner call did not
  set keeps the outer value.
  - `run_instruction` and `run_tests` keep the invocation's values for every class they were
    not handed. Today they rebuild those from defaults (§6). Only a library caller's
    `options=` is a layer; the instances `otto test` prepared from its own flags travel with
    the recorded flags (above), so an unset `otto test` flag is given to nobody.
- **An entry point's own instance comes first for its own bodies.** Every `otto.project`
  function, and every body that calls another body, has one instance of otto's class for the
  call: the one it was handed, the default it builds when handed none, or the one the calling
  body built. (Handed a snapshot instead, as the `ensure` marker and `install --ensure` do,
  otto's class is built from the snapshot by name, as today.) Its bodies are built from that
  instance name by name, as today, and only then
  from the set; and a read of that class inside the call returns that instance. So
  `otto.project.uninstall_tools()` called from inside `otto run install-tools --toolchain`
  still runs with `toolchain=False`, in the body and in any hook that reads the class, and a
  project's added `variant`, which otto's class does not have, keeps the invocation's value.
- **The three kinds of instance differ only in what they give other readers by name:**

  | The instance | Gives to other classes |
  | --- | --- |
  | One a caller built and handed in (`opts=X`, `options=[X]`, `use_options(X)`) | all of its fields, defaults included: a dataclass cannot say which were set |
  | The default an `otto.project` function builds for `opts=None` | nothing |
  | One a calling body built (`cleanup` for `uninstall`) | the fields the body set (`product_logs`), which the call site names, since the instance cannot say |

  So a hook's unrelated `dev: bool = False` reads its own default under
  `otto run install-tools` and under `otto.project.install_tools()`, and `True` under
  `otto.project.install_tools(opts=InstallToolsOptions())`. The guide states this once, with
  this example. Under `cleanup --no-debug-logs`, the `uninstall` body still receives
  `debug_logs=True` from the instance `cleanup` built, as today, and every other reader still
  sees the `False` the user typed.
  - A direct call of a body method with an instance the caller built lays nothing: the
    parameter is what was handed, and hooks below read the set. A caller that wants hooks to see
    it wraps the call in `otto.use_options`.
- **Values are read-only.** otto does not copy what it is given. Assigning to a returned
  instance, or mutating a list it holds, changes nothing for other readers by contract and is
  not supported.

**Where the values live.** These are the rules a user can observe; the data shape is the
builder's.

- **Recorded flags belong to a context and to every context opened inside it.** A nested
  `open_context(variant=...)` inside an instruction sees `--debug-level 3`. "Opened inside" is
  decided when a context is built: one built while another is active reads through to that
  one's recorded flags until it is bound itself, whether `open_context` built it or the caller
  constructed it by hand. Two contexts built independently keep independent flags, so
  `a.bind_verb_options(...)` and `b.bind_verb_options(...)` each read back their own, as today.
- **`ctx.verb` is the group of the command the context was last bound for.** A library call
  no longer changes it for its duration, since it no longer rebinds the context (§6).
- **Recorded flags are visible to every task of the invocation**, the closing sweep included.
  They are not task-scoped: `bind_verb_options` called inside a helper task must still be
  visible after it returns, as it is today.
- **Layers are task-scoped and belong to no context.** Two tasks that each lay values see only
  their own; a task started inside a layer keeps it for its lifetime. A layer applies over
  whichever context's flags are being read, so `with otto.use_options(...)` around
  `run_instruction(other_ctx, ...)` applies. This replaces the bind-and-restore on the shared
  context object that `run_instruction` and `run_tests` do today, which is not safe for two
  concurrent calls.
- **With no context at all** (a unit test of a product), a read sees the defaults and the
  layers. Nothing is cached process-wide.
- **A command that parses options with no context** records them for its own run. A project's
  `@cli_command(options=Cls, lab_free=True)` has no context to record on: what it was given is
  held for the command's body and everything the body starts, and dropped when the command
  returns, so a second run in one process starts clean. It is not a caller's layer, so its
  unset fields are given to nobody, and its "flags pending" mark (below) lives with it.
- **`bind_verb_options` replaces the context's recorded flags**, as today; it does not layer.
  `verb_binding_preserved` restores them. `bind_verb_options` gains an optional keyword naming
  the command (`command="install"`), so the classes registered for `"run install"` are built
  and validated with the group's; without it, it binds the group's classes, as today.
  `verb_option_source` returns a snapshot of the recorded flags.

**The window before the flags are read.** The context is active while the command line is still
being parsed, and `otto host` builds the host during that parse. A read there would see
defaults that the flags then contradict.

- Every command that accepts registered options (§5.4), and a project's command that declares
  `options=`, mark
  "flags pending" when the command is entered, and every such command records before its body
  runs, even when it records nothing. The
  mark is cleared at the one place every executed command passes, not only in the shared
  preparation, so a command registered directly on a group, and the `-n --probe` dial of a host
  command with no covering class, do not stay pending.
  - **Which commands mark changes in stage 2.** Stage 1, as merged, marks `run`, `test`,
    `host` and a command with its own `options=` class, from a fixed set in the command-line
    layer. Stage 2 replaces that set with the one reader of §5.4, so every command that reader
    says accepts marks: also `otto cov`, `otto docker` and every lab-bound plugin command that
    has not said otherwise. The mark does not depend on whether any class covers the command.
    Under those commands a read made while the lab is being built (a host's or a product's
    constructor) raises, where stage 1 answers defaults, also for a project that registers no
    class at all (§6 item 17). `otto link`, `otto tunnel` and `otto monitor` do not accept
    (§13 item 20), so they never mark.
- A read while pending raises `OptionsNotAvailableError` saying the command has not read its
  flags yet. `host_class_for_id` and `try_ensure_lab` catch every exception today; this one
  passes through them, so a constructor that reads an option fails loudly instead of quietly
  losing the host's command menu.
- Every other command and every library context is never pending, and reads defaults.
- Option values are read in bodies and hooks, not in constructors.

**Two limits, stated in the guide.**

- A field's secrecy is per class. A class that declares a name as plain `str` reads the raw
  value another class declares `SecretStr`.
- Names are shared across projects without a warning. A project gives the names that are its
  own a prefix (`acme_variant`).

### 5.3 The lookup

```python
def get_options(cls: type[T]) -> T: ...          # otto.get_options
class OttoContext:
    def options(self, cls: type[T]) -> T: ...    # unchanged signature
```

The two calls match (owner, 2026-12-01): the same signature, an options class in and its
values out, over one lookup. `otto.get_options(Cls)` returns what the in-force
context's `ctx.options(Cls)` returns, or the class's defaults with no context (a contextless command's flags
when one holds them).

- **It answers for any options class**: a class registered for commands, an instruction's own
  `options=` class, one of otto's (`InstallOptions`), or a plain `@otto.options` class that is
  registered for nothing.
- **It does not depend on the command or on registration.** Under a command that does not offer
  a class's flags, each field reads its own default unless someone gave that name a value
  (§5.2). A user who expects a flag on a command that does not have it is told `No such option`
  by the parser.
- **One instance per class per layer.** Two reads return the same object, as `ctx.options`
  does today. A new layer builds its own only for a class one of whose names it sets; a class
  the command prepared is still that prepared instance inside a block that touches none of its
  names.
- **`ctx.options` reads its own context's recorded flags and the task's layers;**
  `otto.get_options` reads the context in force's, or none. Wherever `ctx` is the context in
  force the two return the same values. Because `ctx.options` reads its own context, it also
  works from a thread that does not inherit the context in force (a plain `threading.Thread`,
  a `run_in_executor` callback).
- **It works without a command and without a context** (§5.2).
- **It is typed.** `type[T] -> T`.

The read can fail in these cases only:

| Case | Raised |
| --- | --- |
| *cls* is not an options class | `OptionsNotAvailableError` |
| The command has not recorded its flags yet (§5.2) | `OptionsNotAvailableError` |
| A field has no default and no value, or the class's own validation rejects a value | `OptionsValidationError`, from `build_options` as today |

A class the command offers is built before any body runs (§5.5), so for it the last row is an
exit-2 usage error as today. A class built on first read can raise it from inside a body; that
is a runtime failure of the command, or a setup error of the test, not a usage error. The
message names the field and the class, and does not claim the command lacks a flag: a library
caller can omit a required field on a command that offers it.

### 5.4 Where a class applies: `verbs=` names commands

The existing keyword keeps its name and its two existing values keep their meaning. An entry
is a command or a command group, written as it is typed after `otto`, in the dashed command
names:

| Entry | The class's flags are offered on |
| --- | --- |
| `"test"` | `otto test` |
| `"run"` | every `otto run` command: each instruction and each project instruction |
| `"run <name>"` | that one `otto run` command, for example `"run install"`, `"run get-logs"` |
| `"host"` | every `otto host <id>` command |
| `"host <name>"` | that one host command, for example `"host install"`, `"host is-installed"` |
| `"<command>"`, `"<command> <name>"` | the same two forms for any other command that accepts registered options (below), for example a plugin's `"flash"` |
| `otto.EVERY_VERB` | every command that accepts registered options, now and later |

An entry is a command path of one or two words, and it covers every command whose path starts
with it. Nothing deeper than two words is written.

- `"run <name>"` names any command directly under `otto run`: an instruction, a project
  instruction, or a command a project hung on the group itself (`@run_app.command()`, a
  sub-group added with `add_typer`), which is an `otto run` command like any other and so gains
  the flags of classes covering `"run"` (§6 item 14). A two-word entry that names a sub-group
  covers the commands beneath it.
- A host id is an argument, not part of the path: `otto host r1 install` is `"host install"`.
- A Typer app that Typer flattens into its one command is a single command and has the
  one-word entry. (`otto monitor` is such an app today, and it does not accept registered
  options, §13 item 20, so an entry naming it is refused; the rule is for a plugin's
  one-command app that does accept.)
- An instruction named `test` is `"run test"`; a second top-level command named `run` is
  refused at registration, as it is today.

- **One list, one registration per class**, as today. `register_options("mod:Cls", verbs=[...])`
  takes the same entries, and the entries are known without importing the class.
- **`otto.EVERY_VERB` means every command** (owner, 2026-11-25; it reverses this design's first
  answer, §13 item 14). It is a named constant, written `verbs=otto.EVERY_VERB`, and it covers
  every command that accepts registered options: `otto test`, every `otto run` command, every
  `otto host <id>` command, `otto cov`, `otto docker`, and every command added later, otto's
  or a plugin's, that uses the lab and does not say otherwise (the default below). A project
  never enumerates commands to say "everywhere".
  - It stands alone. `verbs=[otto.EVERY_VERB]` is accepted as the same thing; beside any other
    entry it is refused, as an entry covered by another is.
  - **The cost is accepted and the guide states it:** a class registered this way gains its
    flags on commands that do not exist yet, so a later command's own parameter can spell one
    of its names. That is the collision of this section, found when that one command's flags
    are built and reported with both owners named. It stops that command and no other (the
    containment below makes that true for a group's help and for completion as well). The way
    out is to rename the field; naming the commands instead gives up the commands added later,
    and the message says so.
  - **Two every-command classes that spell one name collide on every command both cover**,
    under the existing rule (one flag per name on a command, unless both inherit the field from
    one class). That is today's rule for `run` and `test`, now with a wider reach, and with
    one relief: only classes of projects that take part are merged (below), so it arises only
    between projects that take part in the same invocation. With no lab selected and no `-E`
    that is every project, so the relief needs a lab or an exclusion. The collision is found
    only by the merge of the command being built, names both owners, and stops that command:
    not at bootstrap, not for a listing, and not for a command that does not accept. The
    advanced page carries the prefix advice (`acme_debug_level`), which §5.2 already gives for
    names shared across projects.
  - A class registered lazily for every command is imported by each accepting command that
    builds its flags: a dispatch, that command's own `--help`, a cold cache rebuild. A warm TAB
    still imports nothing (§7).
  - Its value is the builder's, within these limits: one object, exported lazily as
    `otto.EVERY_VERB`, usable in both registration forms without importing the class.
    `verbs_for` returns `[otto.EVERY_VERB]` for such a class, a list as for any other.
- **Plain `@otto.options` still registers nothing** (owner, 2026-11-25). An instruction's own
  `options=` class is written that way, and its flags belong to that instruction alone. An
  empty list is refused, as today.
- **An entry covered by another is refused** (`["run", "run install"]`), like a repeated verb.

**Which commands accept registered options is open, and declared where the command is
registered** (owner, 2026-11-25: "otto's first-party verbs use the same infrastructure that
third-party plugins use").

- **The declaration.** `register_cli_command(..., accepts_options=...)` and
  `@cli_command(accepts_options=...)` set a field of `CommandSpec`, in the shape `lab_free`
  and `gate` have today (`leaf_is_lab_free`, `leaf_is_gated`) and the scoping design's
  `scoped` will have: the field, a marker one command
  under a group can carry to differ from its group, and one function that reads both. Its
  docstring says "flags of registered options classes", since every command accepts options
  in the plain sense. otto's `run`, `test` and `host` are registered through it like any
  plugin's command, and nothing in the command-line layer holds a second list of the commands
  that accept options: the entry check, the site that offers flags, the "flags pending"
  mark (§5.2) and the completion collectors ask that one reader.
  - **The field has three states**: `accepts_options: bool | None = None`. `True` and
    `False` are what a registration said; `None` is a registration that said nothing, which
    is every registration that exists today. The marker on one command has the same three
    states, an absent marker being `None`.
  - **The one reader answers for one command**, from its registration and its callback, as
    `leaf_is_lab_free` does: the command's own marker when it carries one; else the
    registration's field when it was set; else the default below, which is "this command is
    not lab-free", asked of `leaf_is_lab_free` and not of the registration alone.
  - **The marker arm applies beneath a group only.** For a top-level command the
    registration decides: its field when set, else "the registration is not `lab_free`".
    That holds for a group and for a single command alike (a function, or an app Typer
    flattens into its one command, which is the top-level command). A marker on such a
    command that disagrees with its registration is a registration error, reported when
    the command is resolved. A lab-free marker on a top-level command's callback (which
    `leaf_is_lab_free` honours today) keeps its meaning for the lab and does not change
    whether the command accepts: the registration's own `lab_free` is what the default
    reads, and a top-level command that is lab-free by its marker alone and wants no
    registered options says `accepts_options=False`. So whether a top-level command
    accepts is known from its
    `CommandSpec`, without importing it, which is what the entry check uses ("When an
    entry is checked", below).
- **The default** (ruled by the owner, §13 item 16): a command that uses the lab accepts
  registered options unless it says otherwise, and a `lab_free` command accepts them only if
  it says so. Nearly every command where a product's or a host's code runs is lab-bound, so
  a plugin's command and one otto adds later are covered without their author knowing the
  keyword, which is what "every command" promises; a settings or schema command gains no
  project flags and imports no project class. A lab-free command that opens its own lab
  (`otto monitor`) stays out until it says so. Consequences, stated because they follow:
  - **The default is decided per command, not per group.** A group that uses the lab can
    hold commands that do not: `otto cov` is lab-bound and six of its commands are marked
    lab-free (`check-stamp`, `kmodcov export` and `check`, `embedded-gcov export`, `check`
    and `finish`). Such a command does not accept unless its own marker says so, and
    an entry that covers its group, or `otto.EVERY_VERB`, passes over it without an error. A
    command under a lab-free group accepts only when its own marker, or the group's
    registration, says so.
  - `otto cov` and `otto docker`, where product hooks run (§5.6), accept registered options.
    This reverses §13 item 8.
  - A lab-bound plugin command that exists today gains the flags of every-command classes and
    of classes that name it, in its `--help` too, when a project registers one (§6 item 15).
  - **`otto monitor`, `otto link` and `otto tunnel` do not accept registered options**
    (ruled by the owner, §13 item 20). `link` and `tunnel` use the lab, so each says
    otherwise (`accepts_options=False`); `monitor` is lab-free and does not say that it
    accepts. None of the three offers a registered class's flags, in its `--help` or in
    completion; an entry in `verbs=` that names one of them is refused like any command that
    does not accept; `otto.EVERY_VERB` does not reach them; and their own parameter names
    (`--verbose`, `--all`, `--port`, `--report`) are not reserved. A read with
    `otto.get_options` under one of them answers as it does on any command that does not
    offer the class (§5.3).
  - The parameter names of every lab-bound command that accepts, otto's and plugins', are
    names an every-command class should not spell.
- **Acceptance belongs to the commands that do the work, not to a group's own callback.** A
  group that accepts options offers them on every command beneath it, at any depth. The
  group's own callback runs before its child's flags are parsed, so a read there raises the
  "flags pending" error of §5.2; a group that runs with no child command offers no registered
  flags and its body reads defaults. The guide for adding a command says both.
- **One implementation offers a covering class's flags and prepares the command, for every
  accepting command, at two moments.**
  1. *When a command's own parameters are first asked for* (its parse, or its own `--help`),
     the flags of the classes covering that command are merged with its own and attached.
     This is done per command and lazily: resolving a group, listing it for `--help`, or
     dispatching a sibling builds nothing for a command that was not asked for. `HostGroup`
     and a group's static children are built eagerly today; the merge must not ride on that.
  2. *When the command is invoked*, after the context is open and before the dry-run seam, the
     shared preparation of §5.5 runs, and the registered fields are taken out of the parsed
     parameters before the command's own function is called (Typer refuses a key the function
     does not declare), with the same value normalisation the command's own parameters get.
     `--help` and a completion parse never reach this moment, so they build and validate no
     class.
  `run`, `test`, `host` and a plugin's command all go through that implementation and have no
  private copy of the merge, the attachment or the preparation. What stays theirs is what
  only they have: an instruction's own class and the parameter annotated with a covering
  class, which `run` adapts before the signature is converted, as today; `otto test`'s own
  flags; a host method's parameters. A plugin's command therefore needs no code of its own to
  receive `--debug-level`: its body, or anything it calls, reads `otto.get_options(Acme)`.
- **What a command offers is decided per invocation, and nothing about it is kept on the
  command.** The classes offered depend on which projects take part (below), so the same
  command can offer different flags in two invocations. This changes how stage 1 holds the
  answer. Stage 1, as merged, fixes it when the command is built: one `LeafOptionSpec` per
  command, three markers stamped on the callback (`stamp_options_leaf`: the command records,
  it finishes its own dry run, and the names to mask), and the set of injected parameters.
  From stage 2:
  - The offered classes, whether the command finishes its own dry run, and the names to mask
    are read from what the shared preparation returned for this invocation (§5.5). None of
    the three is stamped on the callback for a covering class. What is fixed for a command
    stays where it is: its own `options=` class, and whether it accepts.
  - The flags attached at the first moment are attached for this invocation. The root group
    keeps a resolved command for as long as the registry does not change (`_OttoGroup`'s
    cache), which is longer than one invocation when a process runs two (a test runner, an
    embedding program), so the attachment must not be left on that object for the next one.
  - A parameter annotated with a class that covers the command is taken out of the
    command's signature and receives the instance whether or not this invocation offers the
    class's flags. Coverage is a fact about the registrations; the offer is a fact about the
    invocation. Otherwise a parameter whose class went out of scope would become a
    command-line parameter of a type the parser cannot convert. Whether the annotation is
    such a class is decided from the registry's entries, by `options_key(annotation)`, and
    resolves nothing. The instance is `otto.get_options(Cls)`, which always answers (§5.3).
- **A failure is contained to its command.** A collision or an import error found while one
  command's flags are built stops that command with its message, and nothing else: the
  group's `--help` still lists the command with its name and help line, and its siblings
  dispatch. Today only dispatch and the tree writer's `get_command` contain such an error; the
  containment moves to where the flags are built. A completion writer never merges (§7), so
  a collision cannot empty what it records, and it resolves each covering class on its own
  (below), so a class that cannot be imported or built is left out of that command's rows
  alone. A command whose own parameters cannot be built is recorded by name, as today.
- `@cli_command(options=Cls)` is unchanged: it is the command's own class, as
  `@instruction(options=Cls)` is an instruction's, and it does not make the command accept
  other classes.
- A command that does not accept registered options offers no flags beyond its own. Its own
  `options=` class is still offered, recorded and read as §5.5 says, and a read of any other
  class under it answers as §5.3 says: defaults, a name someone gave, and the task's layers.

**A project that is out of scope offers no flags** (owner, 2026-11-25: "an out of scope option
should NOT appear as a flag").

- A class's flags are offered only when the project that registered it takes part in the
  invocation.
- **A project takes part when the scoping design's answer keeps it, and that is the whole
  question**: `participating(...)` for the invocation's selection (`-l`, `-I`, `-E` and the
  project's own patterns; `2026-11-24-configuration-first-scope-design.md`), on a dispatch,
  in help, on the completion fast path and in the shim. Whether a project's load error is
  fatal is a different question and keeps its own answer: a project that a kept project
  requires has fatal errors and is still not kept (`classify_load_errors` records its
  inactive reason beside the fatal verdict), so its flags are not offered (§13 item 22).
- **Whose class it is, is what the registry recorded when it was registered**, not where the
  class is defined. A registration the registry attributes to no project always applies: that
  is otto's own classes, which are registered under the existing first-party marker, and a
  class a script registers outside any project's init modules. An otto class a project
  registers for itself is that project's.
- **A body's own class is offered by the same answer.** A project instruction's flags are the
  options classes of its bodies (`otto run install` merges every body's class), and each
  body records the project that declared it. Today every project's body class is merged
  whichever projects take part, so an out-of-scope project's body flag is on the command.
  From stage 2 a body's class is offered only when its project takes part; otto's own
  bodies always are. This is the tier of the flags (§7), not of the walk: which bodies are
  built and run is still decided with the lab loaded (`_walk_order`, §5.5), so a body can
  have its flags offered and not run, as a host-starved project's does.
  - **The clash check between bodies leaves bootstrap.** Today
    `check_project_instruction_options` merges every project instruction's body classes
    once every project has loaded, across all projects, and a clash is an uncontained
    bootstrap failure that stops every command. It cannot stay there: bootstrap runs before
    the command line is read, so it cannot know which projects take part. From stage 2 the
    clash is found by the same merge, after the same filter, when that project
    instruction's flags are built. It names both projects as today, and stops that command
    and no other (the containment above). Two projects whose body classes clash and that
    never take part together no longer stop anything (§6 item 18, §13 item 23).
- Typing the flag of a project that is out of scope is the parser's `No such option`, and
  nothing more (ruled by the owner, §13 item 21): otto does not look the spelling up among
  the classes it filtered out, and the message names no project. The flag comes back when the
  project takes part again: with a lab its patterns match (`-l`), which is the common case;
  named with `-I`; or no longer excluded with `-E`. An exclusion wins over a selected lab
  whose patterns match the project, as it does for everything else: `-l <lab> -E <project>`
  leaves the project out. A name given to both `-I` and `-E` is refused before any command
  is parsed, as today, so the two switches never compete over one project.
- **The selection is validated where it is first read.** A name given to `-I` or `-E` that no
  discovered project carries is the existing usage error (`validate_project_switches`: exit
  2, naming the name and the closest match). Today it is raised in the command's preamble,
  after the command's flags are parsed. With flags that depend on the selection that is too
  late: `-I acm` for `acme` leaves `acme` out of scope, and the user would be told
  `No such option` for a flag that exists, where today the typo is named. So the check
  also runs where the selection is first read, before any command's flags are built.
  - **The check takes the selection it is handed.** Today `validate_project_switches` reads
    the root callback's record itself and returns silently when the record is absent, so
    calling it earlier, before the callback has recorded, would check nothing. It takes the
    selection `scope_selection` returned (§7) as its argument, and both callers pass it: the
    early read, and the preamble. Nothing but `scope_selection` reads the three root
    parameters from a context's parameters (§9's guard).
  - **The preamble's call stays, and for some commands it is the only check.** A command
    that does not accept registered options and does not otherwise read the selection
    before its body (`otto link`, `otto tunnel`, `otto monitor`, a lab-free command that
    does not say it accepts) has no early read, so the preamble is where its
    `-I` and `-E` names are checked, as today.
  - Every help that reads the selection reports the typo too, where today help skips the
    check on purpose (§6 item 20, §13 item 29).
  - This is not the hint §13 item 21 rules out: it reports a wrong `-I` or `-E` name, and
    looks no flag up.
  - Completion never fails: under a completion parse nothing is validated, and a name no
    project carries selects nothing.
  - **A lab name is not validated there; an unknown lab is reported when the parse fails**
    (ruled by the owner, §13 item 24). Whether a lab exists is known only by asking the lab
    sources, which a command's `--help`, a TAB and a command line that works must not do
    before their time. So `-l` with a name no source declares, on a line that also passes
    the flag of a project whose patterns do not match that name, fails the parse with
    `No such option`, and the check runs then:
    - **Where.** The root group already wraps every command's parse and catches the
      parser's `No such option` (to say that a global option goes before the command). By
      then the root callback has run, so the selection and the projects exist. When the
      selection names a lab (`-l` or `OTTO_LAB`; with none there is nothing to check),
      that handler first runs the lab check.
    - **What it calls.** The load step of `build_lab_and_view` (`otto.session.lab`): the
      sources, the inventory view, `load_lab`, and the translation of its errors into
      `LabBuildError`. That step is extracted into one function which
      `build_lab_and_view` calls and the handler calls, so the unknown-lab error is built
      at one site. The handler does not call `ensure_lab_context` (no context is bound, no
      reservation gate is built, no close callback is registered) and does not register
      container hosts, which `build_lab_and_view` does after its load step.
    - **What replaces the parser's error.** Only `LabBuildError` of kind `unknown_lab`:
      it is raised as it is on a line that parses, with the message and exit status the
      lab load gives it today. Every other outcome leaves the parser's `No such option`
      as it is: the load succeeds, the lab is out of reach, a source or the inventory
      cannot be read, or anything else is raised. A lab that exists and that the
      project's patterns do not match is therefore the bare `No such option` of §13
      item 21.
    - **Several labs.** The load reports its first error, as it does today, and that one
      error decides: `-l a+labb` with `a` declared reports `labb`; a first lab that is out
      of reach hides an unknown second one, and the parser's error stands. No order is
      added here.
    - **It asks nothing about the option.** Whenever the load step raises the
      `unknown_lab` error, that error replaces `No such option`, whichever option failed
      and whether or not the command accepts registered options; the user fixes the lab
      and sees the option error next if there is one.
    - **Failure path only, and it has a cost there.** A command line that parses, a
      `--help` that parses and a completion parse never reach the handler, so none of
      them asks the lab sources earlier than today. A line that fails with `No such
      option` under a lab that exists pays one lab load before the parser's error is
      printed; no cheaper question gives the lab load's own answer, since a source's
      contribution is loaded before a name is found undeclared. A line that asks for
      help and also fails its parse (`--typo --help`) is a failed line, and gets the
      check.
    - **Without otto's root group** (a sub-app driven directly by a test) there is no
      handler, and the parser's error stands.
    Without such a flag the parse succeeds and the lab load names the unknown lab, as
    today.
- Nothing else about the class changes. `otto.get_options(Cls)` still answers, with the class's
  defaults and any name someone gave (§5.3), so a hook shared with an in-scope project does
  not fail.
  - **An environment variable of a class that is not offered is not read.** A field declared
    with `envvar=` takes the variable through the parser, and the parser has no such
    parameter when the class is out of scope. Nothing reports it: the variable stays set,
    the name is given by nobody, and a read returns the class's default (§6 item 13). The
    guide says so beside `envvar=`.
- **The classes are filtered before anything is built from them.** The classes covering a
  command are narrowed to those taking part first; only then are they imported, merged and
  checked for collisions. So a collision, or an import error, in an out-of-scope project's
  class cannot stop a command, and two projects do not collide in an invocation that keeps
  one of them out. With no lab selected and no `-E`, every project takes part (the scoping
  design's rule: no lab, no inference), so two projects that are never used together still
  collide on a command line that names no lab.
- **Registration errors are not filtered.** A malformed entry, an unknown first word or an
  unknown command name is a fact about the project's files, not about this invocation. It
  keeps the attribution and the judgement §5.4 gives below (fatal for a project that takes
  part or is required by one that does, one warning otherwise), which the scoping design does
  not change.
- **`scoped=False` does not change the filter** (§13 item 25). The scoping design lets a
  command opt out of scoping so that its body sees every project and the whole lab. Which
  flags a command offers is not read from that field: a class is offered by the answer
  above on every command that accepts.
- The answer is the scoping design's own and is never recomputed here (§7 says which of its
  readers each caller uses).
- This is a change for a project that relies on an inactive project's flags today (§6 item 13).

**One coverage operation answers "which registrations cover this command", and it resolves
nothing.** It works on the registry's entries as they were registered: it takes a command
path and the projects kept, and yields the registrations that cover the path, each with the
project the registry recorded for it, lazy references still unresolved. It asks nobody which
projects are kept: the command-line layer passes them, and a caller that passes none (a
library process, a cache writer) keeps every project. Flag synthesis, recording, injection
and the completion collectors all start from it.

**Resolving a registration is a second step, one registration at a time**, so each caller
decides what a failure means. Today `verb_option_classes` does both at once: it resolves
every reference as it goes, raises on the first that fails and returns nothing partial.

- A dispatch, and a command's own `--help`, resolve each registration the operation yielded
  and stop at the first failure: an import error in a class that is in scope stops the
  command, as today. A class that was filtered out is never imported.
- A completion writer resolves each and keeps the ones that succeed (§7).
- Injection resolves none (above).

**When an entry is checked.** Its form and overlaps are checked at registration. Whether it
names a command is checked where the commands are known, without importing anything extra:

- The first word of any entry: by the command-line layer, once every project's init modules
  have run, against the registered commands. This check imports nothing: a `CommandSpec` is
  known without importing its command, lazily registered or not, group or single command.
  - **A one-word entry is judged here, by the registration alone**: the first word must
    exist and its registration must accept (the declaration above). So `verbs=["link"]` is
    refused at startup without importing `link`. A command that exists and does not accept
    gets its own message, which says so and lists the commands that do.
  - **A two-word entry requires here only that the first word exists.** The command or
    sub-group it names is judged by the one reader when it is resolved, since a command
    beneath a group can differ from its group. A named command that does not accept is an
    error there, reported like an unknown name, and so is a sub-group under which no
    command accepts (`"cov kmodcov"`).

  The registry and its coverage operation live below the command line and ask nobody: the
  operation takes a command path and answers from the entries, so a library process, which
  never loads the command line, never judges a first word. (Today `verbs=["tset"]` raises at
  the decorator, because the two verbs are a fixed list; it is now found at this check, §6
  item 16.)
- An entry whose command belongs to a plugin that may not be installed is still an error when
  that command is absent: otto cannot tell an absent plugin from a typing mistake. A project
  that supports both registers such a class only when the plugin is present, and the guide
  shows how.
- `"run <name>"`: at the same moment, against the instruction tables and the commands hung on
  the `run` group.
- `"host <name>"`: when the host commands are built (an `otto host` dispatch or `--help`, and
  the completion-cache rebuild), because a host class's commands exist only once it is
  imported, and bootstrap must not import `otto.host`.
- `"<command> <name>"` for any other accepting group: when that group's commands are built, as
  for `host`, because a lazily registered group is imported only when it is used.
- `otto.EVERY_VERB` names no command, so it has nothing to check.

A registration made after its check has run is checked when it is made. The lifecycle:

- The startup check runs once for each bootstrap result, after bootstrap and before its
  findings are printed and judged. It is not keyed on the registry's revision: a new
  bootstrap result is checked again whatever the registry holds.
- The registry holds one optional checker, a callable, and installs none itself. Once the
  startup check has run, the command line sets it, and clears it when the invocation ends.
  The checker is the entry check's own judgement, the same function the startup check
  calls for each entry, called at a second moment.
- While a checker is set, a registration calls it before it is recorded. A bad entry
  raises `OptionsRegistrationError` at the registration call, as an unknown verb did at the
  decorator in 0.20.0, and nothing is recorded. An error found this way is not appended to
  the bootstrap result: its findings have been printed and judged by then.
- A two-word entry under a group that is not resolved yet passes the checker and is judged
  when the group is resolved, like one registered at startup.
- A library process, which never loads the command line, installs no checker and judges
  nothing (above).

An error the startup check or a group's resolution finds names the class, the entry and close matches, is attributed to the project
that registered the class, and is judged by the classifier that judges every project load error
today (`otto.session.projects.check_projects`): fatal when the project is active, named by
`-I`, or required by an active project; one warning otherwise. This design restates none of
that policy.

- A `"run <name>"` error is found at bootstrap and travels with the other bootstrap errors.
- A `"host <name>"` error is found later, so it is added to the same result, printed as its own
  warning line, and judged at the command's existing gate before the body runs. It is seen only
  on an `otto host` command or a cache rebuild; `otto run` and `otto test` never see a mistyped
  host entry. A name is checked against the commands of every registered host class together.
  A `"<command> <name>"` error for another accepting group travels the same way and is seen
  only under that group.
- A cache rebuild contains either error, as it contains a command that cannot be built today.

**A command's flags** are its own (an instruction's `options=` class and plain parameters, a
project instruction's body classes, a host method's parameters) followed by every class
covering it, merged by `merge_option_params` under its existing rule. From stage 2 the body
classes and the covering classes are those of the projects taking part (above).

**Host commands** have three extra points:

- **Only the command being run resolves registrations.** `HostGroup` builds every verb's command
  on any host dispatch today; the merge must happen only for the command actually resolved, so
  `otto host r1 ls` does not import a class registered for `"host install"`, and a collision on
  one command cannot stop another.
- **Reserved names.** A registered field may not spell a parameter of the host method or the
  wrapper's context parameter. The check compares the flag spellings as well as the Python
  names, in the shared merge, so `run` and `test` gain it too. It is reported when that host
  class's command is built, and a cache rebuild contains it. The `otto host` group's own options
  (`--hop`, `--term`, `--transfer`) are parsed before the command and are not reserved.
- **`"host"` and `otto.EVERY_VERB` share one namespace with every host command's parameters**,
  present and future: `user`, `force`, `timeout`, `sudo`, `owner`, `wait` and about forty
  commands' worth. A new otto parameter can therefore collide with a project's field. The
  guides say so where they introduce the every-command class, and give the prefix advice
  above.

`verbs=["run", "test"]`, the form every existing project uses and the scaffold wrote until
stage 3, means exactly what it means today. It does not come to mean every command: a project moves to
`otto.EVERY_VERB` by writing it.

### 5.5 What each entry point does

| Entry point | Flags offered | Values recorded |
| --- | --- | --- |
| `otto run <instruction>` | own class, plain parameters, classes covering it | given flags of the own class and the covering classes |
| `otto run <project instruction>` | each body's class, classes covering it | given flags of those classes |
| `otto test` | otto's test flags, classes covering `test` | given flags of the covering classes |
| `otto host <id> <command>` | the method's parameters, classes covering it | given flags of the covering classes |
| A project's `@cli_command(options=Cls)` | `Cls` and its own parameters, as today; also the classes covering it, if the command accepts registered options | given flags of `Cls`, and of the covering classes if it accepts them |
| Any other command that accepts registered options (§5.4) | its own parameters, classes covering it | given flags of the covering classes |
| Any other otto command | unchanged | none; every class reads as defaults |
| A script or library caller | none | the instances it hands in (§5.2, §5.7) |

**One preparation, shared.** "Split the command's own fields from the option fields, keep what
was given, record, build and validate the offered classes, collect the sensitive names" becomes
one synchronous function, used by the standalone-instruction wrapper, the project-instruction
leaf, `otto test`, the host command wrapper and `@cli_command`. It is written three times today
and host would be a fourth. What follows it stays where it is: `otto test` is synchronous and
drives pytest's runners, the instruction wrappers await an asynchronous dry-run tail, and those
tails are not merged. The instances it builds are carried into the call, not flattened and
built again: `otto test` builds its options and `run_tests` rebuilds them today, so a validator
that rewrites a value runs twice.

A command is prepared once. Stage 1 calls the preparation from the existing wrappers (the
caller list above is stage 1's). From the stage that opens the declaration of §5.4, it is
called at the second moment of §5.4's one implementation, for `run`, `test`, `host` and a
plugin's command alike; a command tells it what is its own (an own class, a walk's body
classes) and prepares nothing itself.

The shared implementation is handed the projects to keep. The move puts `run` and `test` on
it keeping every project, whatever the selection, as they do in 0.20.0. So the move itself
changes nothing a user of 0.20.0 sees: on every `otto run` and `otto test` command that
carries registered flags today, under any selection (`-l`, `-I`, `-E` or none), the flags have
the same spellings and help text, in the same order (a covering class's flags already come
last), with defaults hidden where they are today, and complete the same way. One new input
starts to work with the move: an entry that names one `run` instruction (`"run install"`)
attaches its flags there.

What does change on those commands is listed in §6 and is made by its own commit, not by the
move:
- item 10 by the commit that changes the shared merge, before the move;
- item 14 by the commit that attaches covering flags to the commands already on the shared
  implementation, before the move: a command hung on the `run` group is one of them;
- items 13, 18 (among the projects that take part) and 19, for `run` and `test`, by one commit
  after the move, which makes those two commands keep the invocation's projects in place of
  every project. That commit is the breaking one. Item 18's other half, that a clash no
  longer stops startup, is made by its own commit before the move.

**From stage 2 the preparation's result is the invocation's only record of what the command
offers** (§5.4). The table above and the rules below read "the classes covering it" as "the
covering classes this invocation offers", and "each body's class" as "the class of each body
whose project takes part". The preparation is given those classes for this invocation and
returns, with the instances, the three answers stage 1 stamps on the callback when the command
is built: that the command recorded, whether it finishes its own dry run, and the names to
mask. The dry-run seam and the would-run line read them from that result. The preparation runs
before the seam (§5.4, the second moment), so the result exists when the seam asks.

**What is validated before any body runs** is what is validated today: the classes covering the
command, a standalone instruction's own class, and the own class of each project body that
*applies* to this run (`_walk_order`; an inactive project's body is not built). A bad value is
an exit-2 usage error. A class the command does not offer is built on first read.

**Dry run.** `-n` builds and shows the same classes and fails the same way. A host command
that carries registered classes is served by the shared dry-run seam (§5.4's second moment
prepares it before the seam), so its options are validated and shown in the dry-run block; a host command with none keeps today's stop before the
leaf. "Carries" is this invocation's answer: a host command whose only covering class is out
of scope carries none. The registered fields are taken out before the method is called, so the
method receives only its own parameters.

**The project walks.** A walk builds and validates every applicable body's class before its
first body runs, and runs the bodies with those instances, for every caller: the command line,
`otto.project.install()`, and an `ensure` marker, which today reaches the first body with later
bodies unvalidated. `status` has its own walk, with its own choice of which projects count; it
calls the same build-and-validate step and keeps its choice. The values stay in force across
`ensure`'s status probe, recovery `uninstall`, install and the render. A failure here is a usage
error on the command line, the exception itself for a library caller, and a setup error under
pytest; the three are not folded into one.

**A body that calls another body** (`cleanup` calls `uninstall`, `is_uninstalled` calls
`status`) keeps `_options_for`: the caller builds otto's class for the callee by hand
(`UninstallOptions(product_logs=opts.product_logs)`), `_options_for` turns it into the class the
project's override declares, and its refusal for a field with no default stays as it is. Two
things change: the rebuild matches by name, and that instance is the callee's own for the call
(§5.2), so a hook under `cleanup --no-product-logs` reads the same `product_logs` the body was
handed.

**A body's `opts` parameter is what it was handed** (§5.2).

### 5.6 Flags for one command

| The flag belongs to | Declare it as | Read it |
| --- | --- | --- |
| A standalone instruction you wrote | a plain parameter, or `@instruction(options=Cls)` | the parameter |
| A command you did not write (otto's seven, a host command), or several commands | a class with `verbs=["run install", ...]` | `otto.get_options(Cls)` |
| A project-action body you override because it must do different work | `@instruction(options=Cls)` on the method, `Cls` inheriting otto's class | the parameter |

All three record the same fact, "this class's flags are on this command", and go through the
one flag merge and the one preparation. `options=` additionally passes the instance as the
parameter. The third row is no longer needed to add a flag; it remains for a project that
replaces what an action does.

- A class attached with `options=` can be read with `otto.get_options(Cls)` from anything the
  instruction calls. Today only the function holds it, unless the class is also registered.
- A standalone instruction's parameter annotated with a class covering the command receives the
  instance. That is today's rule in the new vocabulary. It holds whether or not the invocation
  offers the class's flags (§5.4).
- A plain parameter is not a class, so nothing below the function can look it up. A value a
  host method or product hook needs belongs in a class.

**A hook runs under more than one command.** `is_installed` runs under `otto run install`,
`otto run status`, the matching host commands and an `ensure` marker, and hooks also run under
`otto cov` and `otto docker`, and under commands that accept no registered flags at all. A
class registered for every command is offered wherever flags can be (§5.4), which is the
simple answer to this. A hook that reads a class whose
flags are on `install` only receives the default everywhere else and cannot tell. That is often
what the author wants, so it is guidance, not a rule otto enforces: *offer a flag on every
command where a user must be able to set what the hook reads, and say what the hook does with
the default elsewhere.* The advanced page carries a table of which commands run which hook
(§8).

### 5.7 Scripts and tests of hooks

A caller that is not a command sets values for a block:

```python
with otto.use_options(Acme(debug_level=3)):
    await host.install()
```

`otto.use_options(*instances)` lays the instances over the set for the block, by the rules of
§5.2. It needs no active context, so a unit test of a product with a fake host can use it. It
is the same operation the library entry points perform for their `opts=` arguments.

Under `otto test` a block opened in a test body, in a sync fixture around its `yield`, and in an
async fixture around its `yield` is visible to the test on every supported Python, 3.10
included. Both reviewers checked this against the pytest-asyncio otto requires (1.4 or later),
which runs fixtures and tests with an explicit context and copies a fixture's changes back; §9
keeps a test as the proof.

One ordering fact goes in the guide: the `ensure` marker's converge is an autouse fixture and
runs before a test's own function-scoped fixtures, so a block opened in one of those does not
steer it. A block in a class-, module- or session-scoped fixture does.

### 5.8 Typing and the editor

- `ProjectContextView` gains an explicit `options(cls: type[T]) -> T`.
- `otto.options` gets precise overloads in place of `-> Any`, so a checker keeps the decorated
  class.
- **`otto.options(Acme)` on a class that was itself already decorated is refused**, with a
  message naming `otto.get_options`. Today it re-decorates and returns the class, so
  `otto.options(Acme).debug_level` quietly reads the class default beside
  `otto.get_options(Acme)` and `ctx.options(Acme)`, which read the value. A subclass of an
  options class is not "already decorated" and is decorated as today. (One reviewer would leave
  this to the guides and typing; §13.)
- Every guide and scaffold example that takes the `ctx` fixture annotates it
  (`ctx: OttoContext`) and reads with `ctx.options(Cls)`; code with no context in hand reads
  with `otto.get_options(Cls)`, which needs no annotation (the two match, §5.3).
- A test in otto's own suite type-checks a small sample (a body, a product hook, a test) with
  `ty`, and with pyright if the project carries it, and asserts the revealed types and the
  reported misspelling.

### 5.9 What this removes

- All four `OptionsNotAvailableError` cases that depend on registration or on the command: "not
  registered", "registered for another verb", "no verb's options are bound", and "registered
  after the verb was bound".
- The need for a `ProjectActions` subclass and a class inheriting `InstallOptions` to add a
  flag to one of otto's commands, and the multiple inheritance to share a field
  (`BedInstall(BedVariant, InstallOptions)` in the worked example).
- The two matching rules: one remains.
- Two of the three copies of the leaf preparation, the three copies of the sensitive-name
  union, and the second build of `otto test`'s options inside `run_tests`.
- The check in `flatten_option_instances` that an instance's class is registered for the verb.
- Internal use of `verb_option_source`, and the bind-and-restore on the shared context object in
  `run_instruction` and `run_tests`. The public methods stay (§6).

## 6. Compatibility

No public name is removed, and no signature loses a parameter. `OptionsSource`,
`bind_verb_options` (which gains one optional keyword), `verb_binding_preserved`,
`verb_option_source`, `OptionsNotAvailableError`, `OptionsRegistrationError`, `ctx.options`,
`ctx.verb`, `register_options` and `@otto.options(verbs=[...])` keep working.
`register_cli_command` and `@cli_command` gain one optional keyword, `accepts_options`, and
`CommandSpec` the matching field (`bool | None`, §5.4); what a command registered without it
gains is items 15 and 17. Two independent
contexts keep independent bindings. `verb_option_source` is no longer used by otto and its
docstring says to read with `ctx.options`.

This is the list of behaviour that changes. Anything not on it is meant to behave as it does
today, and a difference found later is a defect.

1. **Lookups that raised now return an instance**: `ctx.options(Cls)` for a class that is not
   registered, registered for another verb, read with no verb bound, or registered late.
2. **`run_instruction` and `run_tests` keep the invocation's values** for classes they were not
   handed; they built those from defaults. An `otto.project` function called with `opts=None`
   still runs with its own class's defaults, and now keeps the invocation's values for names
   its own class does not have (a project's added `variant`). A caller that wants defaults
   hands in a default instance.
3. **The instance path matches by name** where it matched by declaring class. More arrives than
   before: a field of the same name in an unrelated class now receives the value, and if its
   type cannot take the value the call fails validation where it passed. Nothing that arrived
   stops arriving.
4. **An unset flag's default is no longer passed by name to another class.** `install --ensure`
   hands install's flags to the project's `status` and `uninstall` classes, and an `ensure`
   marker hands `otto test`'s; a flag the user typed still arrives, a flag left alone now leaves
   the other class its own default. For a project whose own classes repeat a name, that shows
   in four cases:
   - the two classes give the name different defaults: the receiving class now uses its own;
   - the receiving class's field has no default: the other class's default used to satisfy it,
     and it is now a missing-field error unless the flag is typed;
   - the receiving class has a validator on the field: it ran on the forwarded default and does
     not run on the class's own default, as pydantic does not validate defaults;
   - the field has a `default_factory`: it now runs for each class built instead of once for
     the command.

   The `-n` plan of a project instruction follows the same rule from stage 2. When every
   project overrides the instruction with a class of its own, an unset flag of otto's own
   class (`--ensure` on `install`) is shown in the plan with otto's own default, the value
   the run itself uses; 0.20.0's preview showed the parser's default, the overriding
   class's. The plan now agrees with the run.
5. **`run_instruction` and `run_tests` accept an instance of any options class**, where an
   unregistered one raised `OptionsRegistrationError`.
6. **`otto.options(Cls)` on a class that was itself already decorated is refused.**
7. **`OptionVerb`** widens from `Literal["run", "test"]` to `str`, `verbs=` also takes
   `otto.EVERY_VERB`, and `verbs_for` returns the list that was registered: command entries,
   or `[otto.EVERY_VERB]`.
8. **`ctx.verb`** is the top-level command the context was last bound for (`"run"`, `"test"`,
   `"host"`, or the name of another command that accepts registered options), also under a
   host command, where it was `None`; and inside a `run_instruction` called from a test it
   stays `"test"`, where it read `"run"` for the call.
9. **A host command covered by a registered class** validates and shows its options under `-n`
   instead of stopping before its leaf.
10. **Two flags on one `run` or `test` command that share a spelling** are refused when the
    command is built; today only a shared Python name is.
11. **A read during command-line parsing** raises with a new message under `otto run` and
    `otto test`, where it raised "no verb's options are bound".
12. **A project walk validates every applicable body's class before its first body** on the
    library and `ensure` paths too, so a bad value in a later project's class stops the walk
    before the first project acts.

13. **A class registered by a project that is out of scope no longer has its flags offered**
    (stages 2 and 3), **and neither has the options class of a body that project declares**
    for a project instruction (`otto run install` and the like). Today every registered
    class's flags, and every project's body flags, are on the command whichever projects take
    part. A command line that passes such a flag fails with `No such option` until the
    project takes part: with a lab its patterns match, named with `-I`, or no longer excluded
    with `-E`. A project that another requires is judged like any other: a shared library
    project that is excluded, or outside the lab, loses its flags, and a hook that reads its
    class receives defaults (§13 item 22). The
    decision is made from the command line and the projects' own patterns, before any lab is
    loaded, so a project whose lab matches but whose hosts do not is still offered its flags.
    A field's `envvar=` is not read while its class is out of scope, and nothing says so: the
    read returns the default.
    A collision or an import error in an out-of-scope project's class no longer stops a
    command; its registration errors are judged as before. This one is breaking in the commit
    sense.
14. **A command hung directly on the `run` group** (`@run_app.command()`, a sub-group added
    with `add_typer`) gains the flags of classes registered for `"run"`. Today only
    instructions and project instructions receive them. It stops working in one case: one of
    its own parameters spells a field of such a class, which is now a collision on that
    command.
15. **A command that accepts registered options and is not `run`, `test` or `host`** (otto's
    `cov` and `docker`, a lab-bound plugin command; not `monitor`, `link` or `tunnel`, §13
    item 20; not a lab-free command under a lab-bound group, such as `otto cov check-stamp`)
    gains, when a project registers a class
    that covers it: the class's flags in its `--help` and completion, validation of them before
    its body, their display under `-n`, the "flags pending" error for a read in a group
    callback, and a collision error on the command if one of its own parameters spells a
    covering field. A project with no such class sees no change but item 17.
16. **An unknown first word in `verbs=`** is reported by the entry check, attributed and judged
    as §5.4 says, where it raised `OptionsRegistrationError` at the decorator. A library
    process that never loads the command line does not report it.
17. **A read of an options class while the lab is being built raises under more commands**
    (stage 2; it changes what stage 1 marks, §5.2). Stage 1 marks "flags pending" under
    `run`, `test` and `host`. From stage 2 every command that accepts registered options
    marks, so a host's or a product's constructor that reads an option under `otto cov`,
    `otto docker` or a lab-bound plugin command raises `OptionsNotAvailableError`, where
    stage 1 answers defaults. It does so whether or not any class covers the command, and for
    a project that registers none. (In 0.20.0 the same read raised "no verb's options are
    bound"; stage 1 made it answer. No release carries stage 1 alone, so for a user of
    0.20.0 only the message changes and the item is not breaking: §13 item 28.) The fix is
    the rule §5.2 already gives: read in bodies and hooks, not in constructors.
18. **A clash between two projects' body classes is no longer a bootstrap failure** (stage
    2). Today two bodies of one project instruction whose unrelated classes spell one name
    stop every otto command at startup, whichever projects take part. From stage 2 the clash
    is found when that project instruction's flags are built, among the bodies of the
    projects taking part, and stops that command only. Two such projects that never take
    part together no longer fail; a library process, which builds no flags, no longer reports
    the clash at all.
19. **What a command offers follows the invocation** (stage 2; it changes what stage 1
    stamps, §5.4). The classes shown and masked under `-n`, and whether a host command
    finishes its own dry run, are this invocation's. Two invocations in one process with
    different `-l`, `-I` or `-E` each see their own flags. The three markers stage 1 stamps
    on a command's callback (`__otto_records_options__`,
    `__otto_dry_run_self_finishing__`, `__otto_sensitive_fields__`) no longer carry the
    covering classes; they were never public, and no guide names them.
20. **An unknown `-I` or `-E` name is reported earlier, and by every help that reads the
    selection** (stage 2). It is the same usage error with the same text. Today the preamble
    raises it after the command's flags are parsed, and help never reaches the preamble, so
    `otto -I acm run install --help` prints help; from stage 2 it exits 2 naming `acm`. That
    holds for the help of every command that accepts registered options, and for
    `otto run --help` once the scoping design's phase 3 filters that listing by the
    selection. A command line with a mistyped `-I` name and a second mistake after it now
    reports the name first.
21. **Completion offers the flags of a command that has an option of a type the cache cannot
    describe** (stage 2). Today one such option, an enum for example, makes the writer record
    the whole command with no flags (`serialize_options` returns nothing for the command).
    From stage 2 every flag is recorded with its spellings, how many values it takes, and
    the completion data the cache can represent (an enum's choices, a declared completion
    source); only what it cannot represent (the values of a completion function that
    declares no source) is missing (§7).
22. **A command line that names an unknown lab and fails with `No such option` reports the
    lab** (stage 2; §5.4, §13 item 24). With the flag of a project the unknown name puts out
    of scope, this is the message 0.20.0 gives for that line, so nothing changes for it.
    With an option no command has (`otto -l labb run install --typo`), 0.20.0 reports the
    option and this reports the lab; the line failed either way. Not breaking.

Whether any of these is breaking in the commit sense is the owner's (§13). Item 13 is ruled
(§13 item 19); §13 item 28 gives a recommendation for items 14 to 21.

## 7. Constraints

- **Import cost.** A command that offers no registered class's flags imports nothing it does
  not import today: no pydantic, no options module, and bootstrap never imports `otto.host`.
  The string form of `register_options` stays lazy: its module is imported when a command it
  covers is dispatched, when the completion cache is built cold, or when something reads the
  class. The import-budget ceilings do not move for a project with no registration, and for a
  project with one they move only on the commands its classes cover.
- **Completion has two readers and both must show host flags.** The shim's per-host-class
  views serialise whatever the live host command builds, so they gain the flags when the cache
  is rebuilt (as candidate rows, not a merged list: the rule below holds for them too). The
  Typer fast path rebuilds commands from cached options with no registry, as it
  does for `test` and `run`; it needs the same for host commands, or an unknown flag's value
  shifts the positionals. Both reuse the existing serialisation and stub machinery, keep the
  per-class scoping, omit a command a class does not expose, contain a command whose flags
  cannot be built, and invalidate an older cache. A warm TAB imports no options module, loads
  no lab and stays O(1) in file operations.
- **Every completion writer records the command as the user gets it.** Today the writers for
  `run`, `test` and plugin commands read flags from the function's signature before Typer
  converts it, a function-loader command records no flags at all, the fast path rebuilds
  `run` and `test` through branches keyed on those two names, and the host-class view builds
  its commands by a route that skips the group. Flags attached by §5.4's implementation would
  be missing from all of them, and a flag the completer does not know shifts the positionals
  after it. So: each writer records, for every accepting command, the command's own
  parameters and the rows of the classes covering it; each reader filters the cached rows
  for the selection and resolves no class; no reader is keyed on a command's name to find
  its flags (the root group's branch that attaches the cached instruction commands beneath
  `run` is about child commands, stays, and belongs to the scoping design's phase 3). The writers
  and readers for `run`, `test` and plugin commands move in stage 2 and the host views in
  stage 3, each with a cache version bump.
  - Every accepting command is recorded, otto's own included. Today the collector that feeds
    the fast path leaves out every first-party command, which is why `run` and `test` have
    branches of their own.
  - What is recorded is enough to parse the line as the live command would: its arguments as
    well as its options, a group's own parameters, and for each the declarative completion
    data the cache can represent: what the completion tree's parameter row already records
    (how many values it takes, its spellings and aliases, its choices, a declared completion
    source). A plugin option's `autocompletion=` function that declares no source cannot run
    on the warm path and is not offered there; the flag itself is still offered, so no flag
    is hidden by this. Today's stubs rebuild options only.
  - **The cache holds the candidates, not the merged result.** A cache is built once and read
    under many selections, so it cannot hold flags already filtered for one. For each command
    it records the command's own parameters and, per covering class and per body class, that
    class's rows with the project that registered it. This is the contributor-set convention
    the scoping design uses for instructions.
  - **A writer describes each class on its own.** It starts from the coverage operation of
    §5.4, resolves each registration separately, and keeps the ones that succeed: a class
    that cannot be imported or built at all is left out, and costs no other class its rows.
    It never merges, so a collision cannot empty a command's record.
  - **A row never drops a flag.** The row for a field always carries its spellings and
    how many values it takes, which is what keeps the positionals after it in place, and the
    completion data the cache can represent: an enum's choices and a declared completion
    source are recorded. What the cache cannot represent about it (the values of a
    completion function that declares no source) is left out of the row, and the flag stays. Today's writer does the opposite: one option of a
    type it does not know, an enum for example, makes it record the command with no flags
    at all (§6 item 21).
  - **A reader filters the rows and unions them.** It keeps the rows of the projects the
    selection keeps, and of registrations no project owns, adds them to the command's own
    parameters, and where two rows share a spelling the first wins. So `-I B` on a later
    TAB shows B's flags. It does not merge as the live path does and detects no collision:
    the live path keeps `merge_option_params`, over classes, unchanged. The two differ only
    where the live command refuses to build, and there completion over-offers, which a hint
    may do; it never hides a flag the live command accepts.
- **"Given" comes from the parser's own record.** Typer's vendored click keeps a source for
  every parameter (`Context.get_parameter_source`; checked on typer 0.29.2, which reports
  `DEFAULT` for an unset flag and `COMMANDLINE` for `--level 0` and `--no-flag`). It lives in a
  module Typer treats as private, so otto reaches it only through its one Typer adapter
  (`otto.config._typer`), which gains this reach and a test that pins it.
- **No threads with asyncio.** Layers are task-scoped by `contextvars`.
- **Public surface.** `otto.get_options` and `otto.use_options` are new public names, exported
  lazily like `otto.options`, recorded in the public-API manifest, and follow the keyword-only
  rule with the class (or the instances) as the positional argument, as `ctx.options` has.
  `otto.EVERY_VERB` and the `accepts_options` keyword join them in the stage that adds each.
- **One registration seam with the scoping design.** `2026-11-24-configuration-first-scope-design.md`
  adds `CommandSpec.scoped` in the same shape (a field set at registration, a per-command
  marker, one reader). That shape exists today for `lab_free` and `gate`
  (`leaf_is_lab_free`, `leaf_is_gated`), and `accepts_options` needs nothing more than it:
  it does not wait for `scoped`, and neither field reads the other (§5.4). The two are one
  mechanism with two fields, not two mechanisms.
- **A command that does not accept options pays nothing**, and a command that accepts them but
  is covered by no class imports no options module, as `run` and `test` do today.
- **"Takes part" is the scoping design's answer, at its command-line tier** (agreed with that
  design's session, 2026-11-25): `participating(projects, selection=...)` in
  `otto.config.scope`, asked once per invocation, with membership tested per class. Whether
  a class's flags are offered is always decided at
  that tier, from the root's `-l`, `-I` and `-E` and the projects' own patterns, and never
  from a loaded lab, including on `otto host`, which has loaded one by the time its command's
  flags are built: a flag must not appear or vanish with the lab's contents. A project whose
  lab patterns match but whose host patterns match no host is therefore still offered its
  flags, and its instructions then refuse, as that design documents.
  - **The selection is read by `scope_selection`, from the root command's parsed
    parameters.** The scoping design's `scope_selection(ctx)` (`otto.cli.invoke`, its phase
    1) is the reader, and this design adds no other. As built there it reads the
    record the root callback leaves (`root_options`), and that record is missing on two
    paths this design needs. The root callback returns before it records when the parse is
    a completion parse (`ctx.resilient_parsing`). And the root group resolves a top-level
    command before it runs its own callback, so a command whose parameters are built when it
    is resolved has no record yet. The parsed parameters of the root command (`labs`,
    `include_projects`, `exclude_projects`; `OTTO_LAB` arrives through `labs`) are set by
    the root's own parse on every path, under a completion parse too, and hold the values
    the record would. So `scope_selection` must read them from the root context, and answer
    "no selection" when that context is not otto's root command (a sub-app driven directly
    by a test), in which case every project takes part. It serves a dispatch, a command's
    `--help`, the in-process completion path, and a TAB that finds the cache cold. The
    `-I` and `-E` names it returns are validated by the caller that reads it first (§5.4).
    Stage 2 makes this change, on top of the scoping design's phase 1, in the way that
    design's session asked for: every phase 1 caller runs after the root callback, and the
    record is the seam that carries what the callback does with those parameters, so a
    reader that works before the callback shares that work and does not restate it. One
    pure function turns the root command's parsed parameters into a `ScopeSelection`
    (suggested name `selection_from_params`); the root callback builds its record through
    it and `scope_selection` calls it. `scope_selection(ctx)` stays the one named seam.
  - **Two readers of those parameters exist today, and they move onto it.**
    `selected_lab_names` (`otto.cli.completers`) reads `labs`, and `_collect_chain_params`
    (`otto.cli.remote_completion`) reads `labs`, `include_projects` and `exclude_projects`
    and builds a context from them; both walk `ctx.params` up the parent chain under a
    completion parse. They become callers of `scope_selection`, so the root parameters are
    read for scope in one place. Stage 2 makes that move if the scoping design's phases
    have not made it first.
  - **The shim mirrors the reader.** On a warm TAB no callback runs and the shim imports
    only the standard library. It already mirrors `selected_lab_names` (`selected_labs` in
    `otto._shim_complete`); from the scoping design's phase 3 it carries the root `-I` and
    `-E` as well and applies that design's standard-library predicate over the cached
    per-project patterns. The differential test holds it equal to the live reader.
  - Building the cache, on any path including a root `--help` that finds it cold: nothing is
    filtered, as above.
- **Nothing decided for one invocation is kept past it.** The selection, the set of projects
  taking part and the flags attached to a command are held for the invocation (the root
  context's lifetime), never on a module, a registry entry or a resolved command object
  (§5.4).
- **One decision, one place.** §5.2's name matching, §5.4's coverage operation and merge, the
  reader that says whether a command accepts, the reader of the selection, and §5.5's
  preparation and walk validation are each one function with every caller named.
- **Secrets.** A field that hides its default from `--help` today does so on every command the
  class covers, host commands included, and its value is masked in the dry-run display.

## 8. Documentation

Documentation is part of each stage, not a follow-up.

**The simple path comes first, alone** (owner, 2026-11-24). Today's options guide puts the lazy
registration form, the collision rules and inheritance in the main body, and that made the
common case hard to find. The rule for every page this work touches:

- **The main page is the owner's debug-level example, told almost verbatim** (owner,
  2026-11-24: "critical to people being able to understand and use this tool"). A product
  supports a debug level; `--debug-level 3` on the command line must reach the function that
  installs the product on a host. The page walks it in three short steps, each one snippet and
  one command line:
  1. *A project-wide option.* One class with a `debug_level` field, kept as the owner gave it,
     registered for every command with `verbs=otto.EVERY_VERB` from stage 3
     (`verbs=["run", "test"]` until then), with one sentence beneath it: the flag also appears
     on commands added later, and a name clash is reported. Prefixes, naming commands instead,
     and what a clash looks like are on the advanced page.
  2. *Using it on the host.* The product's `install(self, host)` reads
     `otto.get_options(Acme).debug_level` and starts the product's logging at that level; then
     the same read in a method of a project's own host class, and `ctx.options(Acme)` in a
     test and in an instruction, which have a context in hand (the two match, §5.3).
  3. *An option for one instruction.* A second class with `verbs=["run install"]` and a
     `variant` field, read in the same `install`, with one sentence and a link on why a hook
     should read classes that cover every command it runs under (§5.6).

  Field validation follows in a few lines. Nothing else is on the page above its "Going
  further" links.
- **Which read the pages teach** (owner, 2026-12-01): a test or an instruction reads with
  `ctx.options(Cls)`; code with no context in hand (a product's or host's hook, a script)
  reads with `otto.get_options(Cls)`. The two match: the same signature, and the same values
  wherever `ctx` is the context in force; `ctx.options` also works from a thread you start
  (§5.3).
- **The example is one runnable file, included into the page.** It lives under
  `docs/examples/` and is pulled in with `literalinclude`, as the getting-started example is
  today, and a test drives it, so the page cannot drift from code that works.
  `src/otto/examples/options.py` and the `otto init` scaffold carry the same example: a new
  project starts with the project-wide class live and the one-instruction class and the
  host-level read as commented lines beside it. *Superseded for the scaffold by §10 item 3
  (#1391, owner 2026-11-27): the scaffold defines the four classes live, with field and
  instruction names derived from the project (owner, 2026-11-30); only the host-level read
  stays a commented line.*
- **Everything else moves to a second page, linked from the first.** A new
  `docs/setup/options-advanced.md` holds: naming commands instead of every command (`"run"`,
  `"run install"`, `"host install"`), what a later command can do to an every-command class and
  the two ways out, the shared-namespace caution, the table of
  §5.6, the table of which commands run which hook with the rule beside it,
  `@instruction(options=...)`, `otto.use_options` for scripts and unit tests, the lazy string
  form, the collision rule, the name-is-the-key rule, sharing fields by inheritance, what a
  project out of scope does to its flags and to a field's `envvar=` with the three ways back
  (§5.4), and the errors.
- **One home per topic.** Other pages link to these two and restate nothing.
- **The reader test.** Each rewritten page is walked by a Haiku or Sonnet reader who is given
  only the main page and asked to add a project-wide flag, add a flag for one instruction, and
  read both where a product is installed on a host. A reader who needs the advanced page for
  that has found a defect in the main page.

The pages:

- `docs/setup/options-classes.md` and the new `docs/setup/options-advanced.md`, as above.
- `docs/setup/customizing-project-instructions.md` and `docs/cli/run/defaults.md`: "A flag of
  your own" leads with a class and `verbs=["run install"]`; overriding the body stays, below
  it, for changing what the action does. The paragraph "On the command line the flag NAME is
  the key" becomes the general rule and moves to the advanced options page, linked from here.
- `docs/examples/getting-started/libs/gs_example/actions.py`: `BedVariant` and `BedInstall`
  reduce to the class and the read.
- `docs/setup/writing-instructions.md`, `writing-tests.md`: annotated `ctx`, the lookup.
- `docs/extend/cli-exposed-verbs.md` and `docs/cli/host/`: registered flags on host commands.
- The guide for adding a command (`register_cli_command`, `@cli_command`): one short section,
  "A project's options on your command": which commands accept them without being asked
  (a lab-free command under a lab-bound group does not),
  the keyword to say otherwise for a command or for one command under a group, what the
  command's users then get, that the command's own parameter names share a namespace with
  those flags, and that a group's own callback cannot read them.
- `docs/configuration/declared-products-tools.md`: how a `class =` product reads an option.
- `docs/cli/dry-run.md`: a covered host command under `-n`.
- The `otto init` templates (`src/otto/init/templates.py`) and `src/otto/examples/options.py`.
- The architecture pages that describe the registry and the completion cache.
- A release note that lists the changes of §6, in the stage that makes each.

## 9. Testing

The entry points must agree, so the tests drive them through one input:

1. **One hook, every entry point.** A product whose `install` records
   `otto.get_options(Cls)`, driven by `otto run install`, `otto host <id> install`, `otto test`
   with an `ensure` marker, `run_instruction`, `otto.project.install()` and
   `otto.use_options`, with the same value given each way. Every one records that value.
2. **Defaults where a flag is not offered**: a class covering one command read under another,
   under `otto cov`, in a bare context and with no context.
3. **The name is the key, and only given values are shared**: `cleanup --no-product-logs`
   reaches a project's `uninstall` class and a hook under it; a flag typed on
   `install --ensure` reaches the project's `status` and `uninstall` classes as it does today;
   an instance handed to `otto.project.install()` reaches a same-named field; a project's
   unrelated `dev` field read under `otto run install-tools` keeps its own default, and takes
   the value when `--no-dev` is typed, and reads its own default under
   `otto.project.install_tools()` with no options; an unset `otto test` flag does not reach an
   install body's same-named field under an `ensure` marker, and a typed one does;
   `otto test --iterations 3` does not reach a class with an `iterations` field; a `render=`
   callback still finds every parsed flag in the source's `kwargs`; a type clash on read names
   both classes.
4. **Layering and isolation**: nested `run_instruction`, `run_tests` and `use_options`; an
   instance handed in is the object read back; `otto.project.uninstall_tools()` inside
   `install-tools --toolchain`; two concurrent `run_instruction` calls on one context;
   concurrent tasks under `do_for_all_hosts`, each inside its own block; restoration after an
   exception and a cancellation; a nested `open_context` sees the flags and two independent
   contexts keep their own; flags recorded in a helper task are visible after it; a read during
   command-line parsing raises, also through the host-class lookup; a host command with no
   covering class reads defaults in its body.
5. **Entries**: each form of §5.4, a covered entry, an unknown `run` command and an unknown
   `host` command with their attribution (active and inactive project), the lazy string form,
   a collision with a host method's parameter by name and by flag spelling.
   - **Every command**: one class registered with `otto.EVERY_VERB` has its flag on
     `otto test`, an `otto run` command, an `otto host` command and a plugin's command, driven
     through one input; a command registered after the class is covered; `[otto.EVERY_VERB]`
     is the same thing and `[otto.EVERY_VERB, "run"]` is refused; a collision with one
     command's own parameter stops that command with both owners named and leaves the others
     working; two every-command classes that share a name stop each accepting command that
     is built, with both owners named, and nothing else: bootstrap passes, `otto --help`, the
     `--list-*` listings and a command that does not accept (`otto link`, `otto schema`) work,
     and so does every command when the selection keeps one of the two projects out; plain
     `@otto.options` still registers nothing.
   - **The declaration**: a plugin group, a nested sub-group under it, a single plugin
     command, a lazily loaded one and a Typer app that flattens each receive a covering
     class's flags with no code of their own, record them, validate them before the body, show
     them under `-n`, and their function receives only its own parameters; a lab-free command
     and one registered with `accepts_options=False` offer none, an entry naming one is refused
     with the message that says so, and one command under an accepting group can opt out;
     a read in a group's own callback raises the pending error; no module of the command-line
     layer names `run`, `test` or `host` to decide whether a command accepts options.
   - **The three states**: the one reader is driven over a table of registration field
     (`True`, `False`, unset) by command marker (the same three) by lab-free or not, for a
     command under a group, and answers the marker, else the field, else "not lab-free"; for
     a top-level command it answers the field, else "the registration is not lab-free", and
     a marker on a flattened command that disagrees with its registration is refused as a
     registration error when the command is resolved, in both directions;
     `otto cov check-stamp` and the other lab-free commands under
     `otto cov` offer no registered flag while `otto cov get` does, under one class
     registered with `otto.EVERY_VERB` and under one registered for `"cov"`, with no error
     for the commands passed over.
   - **The entry check**: `verbs=["link"]`, `["tunnel"]` and `["monitor"]` are refused at
     startup, each with the message that says the command does not accept, and none of the
     three modules is imported (an import counter); `"cov"` passes; a one-word entry naming
     a lazily registered single command is judged from its registration, with no import;
     `"cov check-stamp"` is an error when `cov`'s commands are resolved, and so is
     `"cov kmodcov"`, a sub-group under which no command accepts, each reported like an
     unknown name, while `"cov"` passes over those
     commands silently; in stage 2 an entry naming `"host"` passes and offers nothing (§13
     item 26).
   - **The pending mark** (§6 item 17): a host class whose constructor reads an option fails
     with the pending error under `otto cov get`, `otto docker` and a lab-bound plugin
     command, with and without a class covering the command, and reads defaults under
     `otto link`, `otto tunnel` and `otto monitor --live`; the body of each accepting command
     reads its values after the mark clears. In stage 2 the same read under `otto host`
     still raises, as it does in stage 1.
   - **Containment**: with one command of a group made to collide, that command fails with its
     message, its siblings dispatch, the group's `--help` lists every command, and a
     completion writer records the colliding command with its own parameters and the rows of
     both classes; a command hung on `run` whose own parameter spells a field of a class
     registered for `"run"` stops with the collision of §6 item 14 and its siblings run;
     nothing is built for a command that was not asked for (a counting double proves
     `otto host r1 ls` and `otto host r1 --help` build no flags for `install`).
   - **Coverage, then resolution**: a dispatch imports no lazily registered class of a
     project that is out of scope (an import counter), and an import error in a class that
     is in scope stops the command; a writer given one class that cannot be imported and one
     healthy class, from two projects, records the healthy one's rows, and a reader offers
     them under a selection that keeps that project; a standalone instruction's parameter
     annotated with a lazily registered covering class is recognised without importing the
     class.
   - **A row never drops a flag**: a covering class with an enum field and a field with
     value completion has every flag offered through both completion readers, each taking a
     value or not as the live command does, and the positionals after them complete in
     place. What the cache can represent about a flag is recorded and offered: an enum's
     choices are, and so is a declared completion source. Only what it cannot represent is
     missing (the values of a completion function that declares no source), never the flag.
   - **The move changes nothing**: for two projects that each register `["run", "test"]`
     classes, the flags, spellings, help text, order and hidden defaults of `otto test` and of
     every instruction and project instruction, and their completion through both readers,
     match a golden output captured before `run` and `test` move onto the shared
     implementation. The golden is taken with no selection and under `-l`, `-I` and `-E`,
     where 0.20.0 offers every project's flags. The commit that makes the move passes it
     unchanged. The commit after it, which makes `run` and `test` keep the invocation's
     projects (§6 items 13, 18 and 19), updates the captures taken under a selection, and
     its diff of the golden removes the out-of-scope project's flags and nothing else. Items
     10 and 14 land before the golden is captured.
   - **Scope**: with two projects that each register a class, and one of them out of scope,
     the in-scope project's flag is offered and the other's is `No such option`, on `otto run`,
     `otto test`, an `otto host` command and a plugin's command, in `--help` and in completion
     through both readers; a lab the project's patterns match, and `-I <project>`, each bring
     it back; `-E <project>` removes it under a lab the project's patterns match, and a name
     given to both `-I` and `-E` is refused as today, before the flag is read; a hook's `otto.get_options` of the out-of-scope project's class returns its
     defaults, also with the field's environment variable set; otto's own classes and a class
     registered outside any project are offered either way; with no lab and no `-E` both
     projects' flags are offered; a plugin command registered `scoped=False` offers the same
     flags as one that is not.
   - **A required project is judged like any other**: with a library project that a kept
     project requires, `-E lib` (and a lab `lib`'s patterns do not match) removes `lib`'s
     registered flag and its body flag on `otto run install`, a hook that reads its class
     receives defaults, and `lib`'s load error is still fatal; the fast path and the shim
     give the same flags.
   - **A mistyped lab name** (§13 item 24), each through the root command:
     - `-l` with a name no source declares, plus the flag of a project whose patterns do
       not match it, reports the unknown lab with the lab load's message and exit status,
       and the same line without the flag gives the identical error; so do `OTTO_LAB`
       with that name, `-l a+labb` with `a` declared, and the line with `--help` added
       after the flag;
     - the same with an option no command has, and under a command that does not accept
       (`otto link`), also reports the lab;
     - a lab that exists and that the project's patterns do not match is the bare
       `No such option`, with no mention of a lab or a project;
     - a lab that is out of reach, a source that cannot be read, a first lab out of reach
       ahead of an unknown second one, and a line with no lab selected leave `No such
       option` as it is;
     - the failure path binds no context, builds no reservation gate and registers no
       container host, and `build_lab_and_view` reports an unknown lab through the same
       function the handler calls;
     - a sub-app driven without otto's root group gives the parser's error;
     - a command line that parses, a `--help` that parses and a completion parse do not
       ask the lab sources before the point where they do today (counted on a recording
       repository).
   - **Body classes**: with two projects that each override `install` with a class of their
     own, the out-of-scope project's body flag is `No such option` on `otto run install` and
     absent from its `--help` and completion; two such classes that spell one name do not
     fail bootstrap, stop `otto run install` with both projects named when both take part,
     stop nothing else, and stop nothing when one project is out of scope; a body whose
     project is host-starved has its flags offered and is not built.
   - **The selection's reader**: `scope_selection` returns the same selection from a
     dispatch, a command's `--help`, a completion parse of the root (where the root callback
     recorded nothing) and for a top-level command resolved before the root callback ran,
     with `-l` given as a flag and through `OTTO_LAB`; a context whose root is not otto's
     answers no selection; `otto -I acm run install --flag-of-acme 1` and the same line
     ending in `--help` exit 2 naming `acm`, not `No such option`; `otto -I acm link ...`
     still exits 2 naming `acm`, from the preamble; the validation called with a selection
     and no root record still validates; the completion parse of those lines raises
     nothing; `selected_lab_names` and `_collect_chain_params` return what `scope_selection`
     returns, and a guard finds no module of the command-line layer but `scope_selection`'s
     that reads `labs`, `include_projects` or `exclude_projects` from a context's
     parameters (the shim is the one mirror, under the differential test).
   - **Per invocation**: one process runs the same command three times through the root
     app, with a project in scope, then out of scope, then in scope again, and checks each
     run's parsing, `--help`, masking and, on a host command, the dry run: the first and
     third offer, validate, show and mask the project's flags and the second does none of
     it, so an implementation that leaves attached flags on the command fails; a standalone
     instruction with a parameter annotated with a covering class receives the instance,
     with defaults, when the class's project is out of scope, and the parameter is on
     no run's command line.
   - **The cache's readers**: under each selection the fast path and the shim offer the
     union of the command's own flags and the rows of the kept projects (the differential
     test); two kept classes that share a spelling offer it once, where the live command
     refuses to build.
6. **Validation before any body** on every walk caller (command, library, `ensure`) and on the
   `status` walk, each failing in its own way (usage error, exception, pytest setup error); a
   rewriting validator runs once under `otto test`; and the dry-run display on a host command
   with and without a covering class.
7. **Typing**: the sample of §5.8, and the refused `otto.options(Built)`.
8. **Import contracts and the import budget** for a command with no covering class, and
   `otto host r1 ls` with a class registered for `"host install"` only.
9. **Completion**: a registered flag on a host command completes through both readers with no
   import, scoped by host class; an older cache is rebuilt.
10. **`use_options` under `otto test`** on Python 3.10: test body, sync fixture, async fixture,
    and the `ensure` ordering of §5.7.
11. **Existing options tests** pass unchanged, apart from those asserting the behaviour §6
    lists as changed.

## 10. Stages

One design, built in stages that each leave `main` working:

1. The set of values, the total typed lookup, `otto.get_options`, `otto.use_options`, the
   layering and isolation rules, name matching on both paths, the shared preparation for the
   existing callers, walk validation, the typing fixes, the removals of §5.9, and the main
   options page with its first two steps (the third, an option for one instruction, needs
   stage 2's entries and arrives with them, so the page never shows a line that fails). After
   this stage a hook reads every class on every entry point; under
   `otto host` it reads defaults. Most of §6 lands here, so its release note does too.
2. Where a class applies: the declaration, the shared implementation of §5.4 with its
   containment, the coverage operation, command entries (`"run <name>"`, and `"<command>"` /
   `"<command> <name>"`), the entry check, the completion writers and readers for `run`,
   `test` and plugin commands, and the out-of-scope rule. The order inside it: the
   implementation is built and proved on a plugin command first; `run` and `test` then move
   onto it as their own commit, keeping every project, against the golden output of §9. One
   commit follows the move: it makes `run` and `test` keep the invocation's projects, and is
   the breaking one (§5.5). The move can be reverted on its own once that commit is
   reverted, and reverting the two gives back `run` and `test` as they were. The landing is
   four commits: this specification, the implementation, the move, and the commit after it.
   - **`host` accepts from this stage, and offers nothing until stage 3.** Stage 1 already
     marks `host` "flags pending" (§5.2), and the mark is now read from the declaration, so
     registering `host` as not accepting would drop the mark in stage 2 and bring it back in
     stage 3. Instead `host` is registered as accepting, and the coverage operation yields
     nothing for a path under `host` until stage 3 removes that one line. An entry that
     names `host` therefore passes the entry check in stage 2 and offers nothing; no
     release carries that state, since stages 2 and 3 ship together (§13 item 26).
   - **This stage follows the scoping design's phase 3.** What it needs from that design, by
     phase:
     - *Phase 1* (its §3.2 to §3.4; built on `lab-patterns-scope`): `participating` and
       `ScopeSelection` in `otto.config.scope`, and `scope_selection` in `otto.cli.invoke`.
       These answer the out-of-scope rule on a dispatch and on a command's `--help`. Two
       things are needed that phase 1 does not have, and stage 2 builds both on top of it
       (agreed with that design's session): `scope_selection` reading the root context's
       parsed parameters and answering "no selection" under a root that is not otto's
       (§7), and the validation of `-I` and `-E` names taking a selection (§5.4).
     - *Phase 3* (its §3.6): the cache's per-project record (lab patterns, or "undeclared"),
       the root `-I` and `-E` carried through the shim's descents, the standard-library
       predicate that `otto.config.scope` and the shim share, and the single cache writer
       with contributor sets. The TAB half of the out-of-scope rule is built on these, so
       it cannot land before them.
     - *Nothing from phase 2*, and nothing from `CommandSpec.scoped`, in whichever phase it
       lands: the declaration needs only the shape `lab_free` and `gate` have today (§7).
3. Host commands receive their covering classes (the coverage operation answers for a `host`
   path, and
   `"host <name>"` entries are checked): flags offered, recorded, validated, shown in a dry
   run and completed. `otto.EVERY_VERB` is exported here, not in stage 2, so that "every command" is
   never true without host commands; the main page and the scaffold switch to it here.
   Here too (owner, 2026-11-27; #1391), every quickstart project and the `otto init` template
   define four classes, read together from their instruction and test bodies:
   - one registered for `otto.EVERY_VERB`;
   - one for `["test"]`;
   - one for `["run"]`;
   - one for `["run <name>"]`.

   One instruction shows that it does not get another instruction's flags, and
   `docs/setup/shared-setup.md` names the four kinds briefly, with a link to the options page.
   Stages 2 and 3 ship in one release. By the owner's rule nothing is released until every
   stage of this design has landed (§13 item 28), so that release carries stage 1 too.
4. The guides, examples and scaffold that were not already rewritten with their stage.

## 11. Left to the builder

- The data shape of the recorded flags and the layers, within the observable rules of §5.2.
- The wording of the errors and of the unknown-command suggestion.
- The name and home of the shared preparation function.
- The cache schema for host-command flags, and for the rows of §7: their fields beyond the
  three §7 requires (the registering project, the flag's spellings, whether it takes a
  value).
- The value of `otto.EVERY_VERB`, and how the shared implementation attaches flags to a
  command it did not build (on the function's signature before conversion, or on the built
  command), within §5.4 and §7, including how an attachment is kept from outliving its
  invocation. Any new reach into Typer's internals goes through `otto.config._typer`.
- The names of the one reader of the declaration (beside `leaf_is_lab_free`), of its
  per-command marker, of the coverage operation and of the step that resolves one
  registration (both in `otto.params`; whether `verb_option_classes` keeps its name on
  either), and where the invocation holds the projects kept.

## 12. Amendments to other documents

`2026-09-26-plain-pytest-tests-and-verb-options-design.md`:

- §4.1: "Verbs must come from `{"run", "test"}`" becomes the entry table of §5.4 here.
- §4.3: a class a command does not offer is built on first read.
- §4.4: `ctx.options(Cls)` no longer raises for a class that is unregistered or registered for
  other verbs.
- §5.4: `run_tests` keeps the invocation's values for a class it was not given.
- The `ensure` paragraph: an install body still sees only the flags `otto test` offers; a class
  that does not cover `test` reads as defaults instead of raising.
- Its out-of-scope line "Verb-wide options for verbs other than `run` and `test`" is taken up
  here for `host` and for every command that accepts them (§5.4: a command that uses the lab,
  unless it says otherwise, and a lab-free one that says so).

`2026-11-24-configuration-first-scope-design.md` (on `lab-patterns-scope`; that design's
session answered each point on 2026-11-26, and the first two are its own edits to make):

- Its R7 ends "like typing a hidden instruction". The owner has since ruled the bare
  `No such option` with no refusal that names `-I` (§13 item 21), so the comparison no longer
  holds. That session changes the ending.
- Its §8 does not say which phase adds `CommandSpec.scoped`; that session assigns it to its
  phase 2. Nothing here waits for it (§10).
- Its phase 3 cache records no required edges: cached flags follow what `participating`
  keeps (§13 item 22). Agreed.
- Stage 2 of this design changes three things in that design's phase 1 code, agreed with
  its session: `scope_selection` reads the root context's parsed parameters through one
  pure function the root callback shares, and answers "no selection" under a root that is
  not otto's (§7); `validate_project_switches` takes the selection as its argument (§5.4);
  `selected_lab_names` (`otto.cli.completers`) and `_collect_chain_params`
  (`otto.cli.remote_completion`) read the selection through `scope_selection` (§7).

`docs/cli/run/defaults.md`: the name-is-the-key paragraph becomes the rule for every path, with
"only a value someone gave". Its line "Different declaring classes: a bootstrap error" is
narrowed to one command: one flag per name on a command, one value per name in an invocation.

`otto.params.declaring_class`: its docstring ("two projects each spelling `lab_env` have two
fields") is narrowed the same way; it still decides collisions on one command.

`otto.project.commands.check_project_instruction_options`, the module docstring of
`otto.project.commands` ("so a clash is a startup error") and the comment at the call in
`otto.bootstrap` ("a cross-project options collision is a declared conflict the user must
resolve"): stage 2 removes the bootstrap call (§5.4, §6 item 18), and the docstring of
`merged_option_params` says where the clash is found instead.

## 13. Calls made in this draft, for the owner to check

Settled by both reviewers:

1. The keyword stays `verbs=`; the conversation's sketches used `applies=`.
2. Entries are command paths (`"run install"`, `"host install"`), not bare names
   (`"install"`). A bare name could not say whether it means the `otto run` command, the host
   command or both, and would collide with an instruction named `test` or `host`.
3. ~~There is no entry that means every command; `["test", "run", "host"]` says it.~~ Reversed
   by the owner on 2026-11-25 (item 14).
4. `"host"` covers every host command, `exec` and `login` included, and so shares their
   parameter names. A project that wants its flags only where products are handled names those
   commands. (The guides led with that until the every-command entry of item 14; the advanced
   page now carries it.)
5. The read is spelled `otto.get_options(Cls)` and the block `otto.use_options(...)`.
6. `run_instruction` and `run_tests` keep the invocation's values (§6 item 2).
7. An unknown command in an entry is an error attributed to the registering project and judged
   by the existing project-error classifier; host names are checked when host commands are
   built.
8. Flags are not offered under `otto cov` or `otto docker`, where product hooks also run.
   (Reversed by item 16's default, which the owner ruled: both use the lab, so both accept.)
9. The flag name is the key on every path (§4).
10. Only a value someone gave is shared by name (§4, §5.2). Both accepted it in the
    confirmation round; one called it better than its own proposal.
11. Recorded flags belong to a context and to contexts opened inside it; independent contexts
    stay independent (§5.2). The reviewers split in round 2 and both accepted this rule in the
    confirmation round.

Decided by the owner, 2026-11-25 (the draft's recommendations, accepted with the document):

12. `otto.options(Acme)` on a class that was itself already decorated is refused (§5.8). One
    reviewer would have left it to the guides and typing, as a break unrelated to the feature;
    the other accepted the narrowed refusal.
13. Of §6 items 1 to 12, which were the whole list when this was decided, items 2, 3 and 4
    are breaking changes in the commit sense: each can change what an existing project's code
    receives. The rest of those twelve are not: a call that raised now answers, a command
    does more, or a name is refused that never did what it appeared to. §6 item 13 came
    later and is breaking (item 19 below); items 14 to 20 are not decided, and item 28 below
    gives a recommendation.

The owner also confirmed that `"run <name>"` takes any `otto run` command: otto's seven, a
project's standalone instructions and its own project instructions alike.

Ruled by the owner after approval, 2026-11-25 (§5.4):

14. There is an entry that means every command, the named constant `otto.EVERY_VERB`, and it
    covers commands added later by otto or by a plugin. The stability cost is accepted and the
    guide states it. Plain `@otto.options` keeps registering nothing. (Given to this design's
    session directly.)
15. Which commands accept registered options is open and declared at registration through the
    mechanism plugins use; `run`, `test` and `host` declare it the same way. (Given in the
    scoping design's session and relayed; it is the same principle that design records in its
    §3.7: "otto's first-party verbs use the same infrastructure that third-party plugins use".)

Calls made in the amendment, for the owner to check:

16. **The default, ruled by the owner on 2026-11-25: a command that uses the lab accepts
    registered options unless it says otherwise, and a `lab_free` command accepts only if it
    says so** (§5.4). The amendment's first draft made the declaration opt-in. Both reviewers
    found that it empties the ruling: a plugin command whose author never heard of the keyword
    stays outside `otto.EVERY_VERB`, and the project cannot bring it in, since an entry naming
    it is refused. The owner was shown the three answers and chose this one. The two he did
    not choose, and what each would have cost:
    - *Every command accepts unless it says otherwise.* The simplest rule and the same default
      as the scoping design's `scoped`. Settings, schema and completion commands then show
      project flags and import project classes unless each is opted out by hand.
    - *Opt-in.* No existing plugin's `--help` ever changes on an upgrade and no otto command's
      parameter names become reserved. "Every command" then means "every command whose author
      opted in", and the documents must say so everywhere they say "every".
17. The keyword is spelled `accepts_options`, beside `@cli_command`'s existing `options=` (the
    command's own class). `options=True` was rejected as one keyword with two meanings. Both
    reviewers kept the name.
18. `run`, `test` and `host` receive covering classes' flags through the same implementation
    a plugin's command does, with no private copy, which moves where `run` and `test` attach
    them today. The alternative, a generic path for plugins beside the three existing ones, is
    less work and is what the owner's principle, and this repository's one-decision-one-place
    rule, rule out. Both reviewers agreed with the move and corrected the draft's "one site":
    it is one implementation used at two moments (§5.4).

Ruled by the owner, 2026-11-25 (raised by the scoping design's session, then given to this
design's session directly):

19. "An out of scope option should NOT appear as a flag." A covering class registered by a
    project that does not take part in the invocation offers no flags (§5.4, §6 item 13). The
    scoping design records the same ruling as its R7. It lands with stages 2 and 3, after the
    scoping design's phase 3 (§10 says what is needed from which phase), and is a breaking
    change there.

Ruled by the owner, 2026-11-26, on the two findings of the third review pass that were his
(§14):

20. "Monitor, link, and tunnel do not get the options." None of the three accepts registered
    options (§5.4). `link` and `tunnel` use the lab and declare `accepts_options=False`;
    `monitor` is lab-free and makes no declaration. The reviewer had proposed the opposite
    (`monitor` declares that it accepts, and `link` and `tunnel` are listed among the commands
    that gain flags, which reserves their parameter names).
21. "Out of scope flags say 'no such option'." The parser's bare message stands (§5.4). The
    reviewer had proposed adding which project offers the flag and how to bring it into
    scope; that lookup is not built.

Calls made while folding the third pass's other findings into the text (§14), for the owner
to check. Two reviewers read them (§14, "Review of the fold"), and item 22 was reversed by
that review. Each is the plainest rule that closes its finding; where the reviewer's proposal
went further, the item says what was left out. **Accepted by the owner on 2026-11-26** ("I'm
okay with all of your recommendations"), item 28's recommendations on what is breaking
included. Item 24 he ruled separately the same day, as it now reads.

22. **Item 19 is read literally: a class is offered when `participating` keeps its project,
    and a project that another requires gets no exception** (§5.4; finding 4). The cost: a
    required library's shared class loses its flags under `-E lib`, or under a lab its own
    patterns do not match, while its load errors stay fatal, and a hook that reads the class
    receives defaults. The alternative is the third pass's proposal, a required arm: a
    project that a kept project requires keeps its flags. It was folded first and taken out
    by the review of the fold, for what it would cost:
    - Whether an error is fatal and whether flags are offered are two questions.
      `classify_load_errors` makes a required project's error fatal and still records why
      the project is inactive; the scoping design's exception for a required project covers
      instructions and root commands, and its R7 gives flags none. The arm would also undo
      "an exclusion wins" (§5.4) for flags.
    - `otto run install -E lib` would offer `lib`'s body flag while the walk drops `lib`'s
      body: a flag offered, never validated, whose body never runs.
    - The completion fast path and the shim would need each project's required edges, which
      only bootstrap's dependency pass fills in, and a TAB runs discovery alone.
23. **A body's own options class is offered by the same answer, and the clash check between
    bodies leaves bootstrap** (§5.4, §6 items 13 and 18; finding 5). The first half is item
    19 applied to the flags `otto run install` merges from every project's body. The second
    half removes a refusal that is deliberate today: a clash between two projects' body
    classes stops every command at startup, whichever projects take part. Bootstrap cannot
    know the selection, so the check can either stay global (two projects never used together
    must still rename a field) or move to where the command is built (this text). The
    reviewer also proposed adding the clash to a once-per-invocation report; this text
    leaves that out and lets the clash stop its own command only.
24. **A mistyped lab name is not validated before the flags are built, and is reported when
    the parse fails** (§5.4, §6 item 22; finding 2). Ruled by the owner on 2026-11-26. `-I`
    and `-E` names are validated up front, because that costs nothing. A lab name is known
    to be wrong only by asking the lab sources, which a command's `--help` and TAB must not
    do. The fold first left `otto -l labb run install --debug-level 3` as `No such option`
    when the project's patterns do not match `labb`. The owner found that odd ("I would
    have thought that it would come back with saying that there was no lab matching") and
    agreed to "only doing that extra work in the error case": when a parse fails with
    `No such option` and a lab is named, the lab check runs then and an unknown lab is
    reported in its place. It is not the lookup item 21 rules out: it asks nothing about
    the option, and a lab that exists but does not match stays the bare message.
25. **`scoped=False` does not change which flags a command offers** (§5.4; a minor finding).
    The alternative is that a command which opts out of scoping is offered every project's
    flags, as its body sees every project. No otto command is both `scoped=False` and
    accepting, so this decides only a plugin's case, and the plain rule needs nothing from
    the scoping design's field.
26. **Between stages 2 and 3, `host` accepts and is offered nothing, and an entry that names
    `host` passes the check and offers nothing** (§10; finding 9). The alternative, refusing
    such an entry until stage 3, needs a temporary second list for a state no release
    carries.
27. **A parameter annotated with a class is injected by coverage, not by offer** (§5.4;
    finding 10). The reviewer wrote "a registered class"; this text keeps today's narrower
    rule, a class that covers the command, so a class registered for other commands only is
    still an ordinary parameter, as it is today. Coverage is read from the entries, without
    resolving the class.
28. **Recommendation on which of §6 items 14 to 21 are breaking in the commit sense**, by
    the rule that a change is breaking when a user's setup, inputs or parsed output stops
    working:
    - **The owner's rule, 2026-11-26: nothing is released until every stage has landed, so
      a change is judged against 0.20.0, the last release, and never against a state that
      only `main` held between stages.** A behaviour that is the same in 0.20.0 and in the
      release that follows is not breaking, whatever stage 1 did in between.
    - *Not breaking, by that rule*: item 17 (a constructor that reads an option under
      `otto cov` or `otto docker` answers defaults in stage 1 and raises from stage 2; in
      0.20.0 that read raised too, "no verb's options are bound", so across the release
      only the message changes).
    - *Breaking through a collision*: item 14. A class registered for `"run"` works in
      0.20.0, and it can now collide with a command the user hung on the `run` group, which
      then stops (ruled 2026-11-26).
    - *Not breaking*: item 15. 0.20.0 refuses a registration that names any command but
      `run` and `test` (`_check_verb_values`: "unknown verb"), so no setup that works in
      0.20.0 has a class covering `cov`, `docker` or a plugin's command, and none can
      collide there (ruled 2026-11-26).
    - *Not breaking*: item 16 (a wrong registration is still refused, later), item 18 (a
      refusal is relaxed), item 19 (nothing one command line shows changes), item 20 (a
      command line that was already wrong fails sooner; help with a mistyped `-I` name now
      exits 2, which is the one visible change) and item 21 (completion offers more).
29. **An unknown `-I` or `-E` name stops every help that reads the selection** (§5.4, §6
    item 20; finding 2). Today's skip is deliberate: `validate_project_switches` runs at
    first use and not in the root callback because, its docstring says, under `--help`
    "there is no invocation to validate". This reverses that for the help of a command
    whose flags depend on the selection. It follows from validating where the selection is
    first read. The alternative, help that prints with the flags the mistyped selection
    leaves, hides the typo and shows a help screen that is missing flags for no stated
    reason.
30. **Stage 3 rulings of 2026-11-30** (owner; §5.5, §8, §10 item 3). Three calls:
    (a) a host command that carries registered classes is served by the shared dry-run seam,
    not made a self-finishing leaf, so one decision serves every command; (b) the `otto init`
    scaffold defines the four classes of §10 item 3 live (#1391), and only the host-level read
    stays a commented line, which supersedes §8's commented-lines wording for the scaffold;
    (c) the scaffold derives its field and instruction names from the project name
    (`--<project>-message`, `<project>-smoke`), so two scaffolded projects on one `OTTOPATH`
    both take part.

## 14. Review record

**Round 1, 2026-11-24.** Astra (14 findings), a fresh Fable (about 30), a builder check (3
questions). All three confirmed §2 against the code and accepted approach A. Folded in:

- The startup check could not see host commands (lazy host classes; bootstrap may not import
  `otto.host`): §5.4 now checks each entry where its commands are known.
- Draft 1 removed or left unstated four public names: §6 now keeps all of them.
- Draft 1's declaring-class key broke `install --ensure` and `cleanup`'s `product_logs`, and
  contradicted `defaults.md`: §4 and §5.2 now key by name. (Astra and Fable found the breaks;
  the change of key is this draft's answer and is not yet reviewed.)
- Concurrency and where the layers live were left to the builder: §5.2 now states the
  observable rules.
- Reads before the flags are recorded would cache defaults: §5.2 now refuses them.
- A host dry run never reached its leaf: §5.5 makes a covered host command self-finishing.
- A fourth copy of the leaf sequence: §5.5 requires one function.
- `HostGroup` builds every verb eagerly: §5.4 requires resolving only the command run.
- Host flag collisions, reserved names and flag spellings: §5.4.
- Two completion readers: §7.
- `ensure` reached bodies unvalidated: §5.5 moves validation into the walk.
- Compatibility list was short: §6 rewritten.
- Hooks run under several commands; `otto.options(Acme)` reads the class default: §5.6, §5.8.

**Round 2, 2026-11-24** (each reviewer read the other's round-1 findings and draft 2).

- Both chose the flag name as the key; Astra reversed its round-1 view.
- Both retracted or rejected the claim that a block in an async fixture is invisible on Python
  3.10: pytest-asyncio 1.4, which otto requires, carries it. §5.7's fallback was removed.
- Fable found that Typer's defaults would be shared by name, and that `opts=None` laying nothing
  would let a nested `uninstall_tools()` read an outer `--toolchain`: §4 and §5.2 now share only
  given values, and `opts=None` lays the function's own defaults as today.
- Both found that draft 2 left the storage and the public binding methods unspecified, and
  split on what the values belong to (§13 item 11). Fable showed a purely task-scoped store
  cannot work: the closing sweep and a `bind_verb_options` call inside a helper task would not
  see it. §5.2 now states the observable rules.
- Astra: only option-class fields may enter the set; `status` has its own walk; the shared
  preparation must stay synchronous and must not rebuild validated instances; a late host-entry
  error needs a route into the existing classifier; `OptionsSource` must stay a snapshot; a
  missing required field stays `OptionsValidationError`. All folded in.
- Fable: who knows a command will record, and the two catch-alls that would swallow the error;
  `cleanup` must keep its hand-built `UninstallOptions`; the new spelling check and the
  no-longer-shared defaults belong in §6. All folded in.
- Astra against Fable, settled here: the `otto host` group's own options are not reserved names
  (they are parsed in another scope); the hook rule is guidance, not a rule otto enforces.

**Confirmation round on draft 3, 2026-11-24.**

- Both accepted the context-ownership rule; Astra withdrew its requirement that a nested
  context start without the outer flags, and Fable withdrew its shared-holder wording.
- Both accepted "only a given value is shared". The parser's record of where each value came
  from was checked on typer 0.29.2 (§7).
- Fable: `otto test` re-hands its instances to `run_tests`, which would have made every unset
  flag given; `opts=None` laying a default instance would have shared otto's defaults by name on
  the library path; the parser reach is private to Typer and belongs in the adapter. Folded in
  (§5.2, §7).
- Astra: draft 3 stated three different rules for what a body-to-body call forwards; a
  lab-free project command that declares options had nowhere to record; §6 item 4 understated
  what stops arriving. Folded in: §5.2 now has one rule (an entry point's own instance comes
  first for its own bodies, and the three kinds differ only in what they give other readers),
  the contextless command, and four cases under §6 item 4.

**Review of the amendment, 2026-11-25** (Astra, 11 findings; a fresh Fable, 15). Folded in:

- "One site" could not both add a flag and be passed only by executed commands: §5.4 now names
  one implementation and its two moments (both reviewers).
- Flags built where commands are resolved would make one collision remove a whole group's
  help: §5.4 requires building per command and lazily, and containing a failure to its command
  on dispatch, in help and in both completion writers (both).
- Completion read flags from places the attachment bypasses, and the fast path was keyed on
  two command names: §7 now says what every writer and reader does (both).
- The coverage resolver lives below the command line and cannot ask a command's registration:
  it answers from the entries, and the first-word check runs in the command-line layer (Fable).
- Entries were undefined for nested groups, a flattening app and a command hung on `run`:
  §5.4 defines an entry as a path prefix (both).
- A group's own callback runs before its child's flags exist: §5.4 says what it reads (both).
- Two every-command classes that share a name fail every command: stated, and reported once
  (Fable).
- Opt-in made "every command" untrue: §13 item 16, which the owner then ruled (both).
- The constant arrived a stage before host commands accepted: §10 moves it to stage 3 (Fable).
- §6 missed what the amendment changes: items 14 to 16 added, items 7 and 8 corrected (both).
- Byte-for-byte parity was required of output the amendment changes on purpose: §9 now pins
  it for an unchanged project against a golden output (Astra).
- The main page's first step had grown a constant, a caution and a link above the owner's
  example: §8 cuts it to one sentence (Fable).

**Second pass on the amendment, 2026-11-25** (Astra; nine findings, eight of its first-round
findings closed or closed by this pass). Folded in:

- A cache filtered for one selection cannot answer another: §7 now caches the candidates and
  has each reader filter, then merge.
- Where each caller learns the selection was unstated, and one sentence said no lab exists
  when `otto host` has loaded one: §7 names the reader per path and fixes the tier.
- Replaying cached flags needs every accepting command and its whole shape, not options only:
  §7.
- Filtering by scope and judging a project's errors pulled against each other: §5.4 filters
  the classes before anything is built and leaves registration errors with the classifier.
- The first-word check could refuse a command that differs from its group: §5.4 splits the
  one-word and two-word cases.
- "otto's own classes" had no definition: §5.4 defines ownership by what the registry recorded.
- Three stale sentences (the `@cli_command` row, `cov` and `docker`, the compatibility
  preamble) and the over-wide parity promise: corrected.

**Third pass on the amendment, 2026-11-25** (a fresh Fable, after the owner ruled §13 item 16;
its scope was the out-of-scope rule, the two revisions above, and the ruled default walked over
otto's own commands). It checked the claims about the scoping design, the library process, the
root `--help`, ownership, and the staging of `otto.EVERY_VERB`, and found them sound. It left
eleven important findings. The owner ruled the two that were his on 2026-11-26 (findings 3
and 8; §13 items 20 and 21), and those rulings are in the text. **The other nine, and the
minor ones, were folded in on 2026-11-26, except the lab-name half of finding 2, which is
open.** Each factual claim was first checked against the code at
`f63efffbe` and against the scoping design and its phase 1 code on `lab-patterns-scope`; every
claim held. The note under each finding says where it went, and where the text departs from
the proposal. The fold was then reviewed ("Review of the fold", below), and the notes say
what that review changed. The calls made are §13 items 22 to 29. Stage 1 does not depend on
any of it.

1. *Where the selection is read (§7, "takes part").* The root callback returns under resilient
   parsing before it records the selection, and Typer resolves a top-level command before the
   root callback runs, so the in-process fast path and a cold TAB have nothing recorded.
   Proposed: read the selection from the root context's parsed parameters (`labs`,
   `include_projects`, `exclude_projects`), which are set under resilient parsing too; one
   reader serves dispatch, help, the fast path and a cold TAB, and the shim's mirror is the
   only other.
   **Folded:** §7 ("Takes part"), §9, §10, §12. The reader is the scoping design's
   `scope_selection`, which reads the callback's record as built in its phase 1 and has to
   change; §12 lists the request. "The only other" was wrong: two completion readers of
   those parameters exist today, and §7 moves them onto it.
2. *An unvalidated selection (§5.4, the out-of-scope block).* `-I` and `-E` names are checked
   after the leaf's parse and a lab name when the lab loads, so a mistyped project name would
   answer `No such option` where today it names the typo. Proposed: the selection is validated
   where it is first read, before any command's flags are built.
   **Folded for `-I` and `-E`:** §5.4, §6 item 20, §7, §9, §13 item 29. **For a lab
   name, ruled by the owner (§13 item 24):** not validated up front, since that means
   asking the lab sources before a command's `--help` and before every parse; reported in
   place of `No such option` once the parse has failed (§5.4, §6 item 22, §9).
3. *The error for an out-of-scope flag (§5.4), for the owner.* The text likens it to typing a
   hidden instruction, but the scoping design lets a hidden instruction reach dispatch and a
   refusal that names `-I`; a bare `No such option` is a worse answer. Proposed: on `No such
   option` only, the root group's existing handler looks the spelling up among the filtered
   classes and adds which project offers it and how to bring it into scope. **Ruled by the
   owner (§13 item 21): the bare `No such option` stands.** §5.4 no longer likens it to a
   hidden instruction. Closed.
4. *Two sets (§5.4).* Flags ask whether the registering project takes part; errors are fatal
   for a project that takes part or is required by one that does. A shared class in a required
   library project would lose its flags while its errors stay fatal. Proposed: a class is
   offered when its project takes part or a project taking part requires it; flags and errors
   ask one function.
   **Settled the other way: see §13 item 22.** The claim holds, and the cost is accepted:
   flags follow `participating` alone (§5.4, §6 item 13, §9).
5. *Body classes (§13 item 19).* `otto run install` merges every project's body class and the
   startup clash check runs across all projects, so an out-of-scope project's body flag still
   appears and "two projects never used together never collide" is false. Proposed: a body's
   own class is offered only when its project takes part, by the same question, and the
   startup clash check joins the once-per-invocation report.
   **Folded:** §4, §5.4 (a body's own class), §5.5, §6 items 13 and 18, §7, §9, §12, §13
   item 23. One departure: the clash is found when that command's flags are built and stops
   that command only. There is no once-per-invocation report, for body classes or for
   every-command classes.
6. *The completion cache (§5.4, §7).* Three sentences disagree on whether a writer records
   flags, and "the live path's merge" cannot be called by a reader that resolves no class.
   Proposed: the merge is two functions, describe a class as rows (name, spellings, declaring
   class, project) and merge rows; the live path calls both, a writer the first with a failure
   contained per class, a reader the second (the shim's copy under the differential test); a
   reader whose merge collides offers the command's own flags.
   **Folded, simplified after review:** §5.4 (containment; coverage, then resolution), §6
   item 21, §7 (the candidates, a writer per class, a row never drops a flag, a reader that
   filters and unions), §9, §11. The merge is not split and no reader detects a collision.
7. *The default is undecidable for a leaf (§5.4).* `otto cov` has lab-free leaves under a
   lab-bound group, and the field has three states. Proposed: `accepts_options: bool | None =
   None`; the reader answers the leaf marker, else the spec field, else "not lab-free"; the
   first-word check uses the spec alone.
   **Folded:** §5.4 (the declaration, the default, "When an entry is checked"), §6 preamble
   and item 15, §8, §9. The marker arm applies beneath a group only, so for a top-level
   command the spec alone is the whole answer.
8. *"Lab-bound" is not "where product or host code runs" (§5.4), partly for the owner.* `otto
   monitor` is lab-free and reads hosts, yet §5.4 uses it as the one-word example, which the
   ruled default refuses; `link` and `tunnel` are lab-bound, so they accept, and have
   parameters of their own that become reserved (missing from §6 item 15). Proposed: `monitor`
   declares that it accepts, `link` and `tunnel` join item 15, and the sentence becomes "a
   lab-free command that opens its own lab stays out until it says so". **Ruled by the owner
   (§13 item 20): none of the three accepts.** §5.4 says so, takes the proposed sentence, and
   notes that the one-word example is refused for `monitor`. Closed.
9. *The pending mark widens (§5.2, §6).* Under the default, `cov`, `docker`, `link`, `tunnel`
   and every lab-bound plugin command mark "flags pending" (`link` and `tunnel` no longer, by
   §13 item 20), so a constructor read during the
   lab build raises where stage 1 answers defaults, even for a project with no such class. §6
   needs the item. And §10 says `host` is registered as not accepting in stage 2, while stage
   1 already marks `host`: in stage 2 `host` accepts and the resolver answers nothing for a
   `host` path.
   **Folded:** §5.2 (which commands mark changes in stage 2), §6 items 15 and 17, §9, §10,
   §13 items 26 and 28.
10. *What a command offers now varies per invocation (§5.4, §5.5).* Stage 1 fixes the offered
    set when a command is built (`LeafOptionSpec`, the markers `stamp_options_leaf` sets, the
    injected-parameter set). Proposed: the offered set, the self-finishing answer and the
    masked names are read from the invocation's prepared result and never stamped on the
    callback; a parameter annotated with a registered class is injected whether or not the
    class is offered; `verb_option_classes` takes the projects to keep and filters before it
    resolves.
    **Folded:** §5.4 (decided per invocation; the coverage operation), §5.5, §5.6, §6 item
    19, §7, §9, §13 item 27. One narrowing: injection follows a class that covers the
    command, not any registered class. The filter works on unresolved entries and resolving
    is a second step, so the filter and the injection import nothing.
11. *Staging (§10, §13 item 19).* The TAB half needs the scoping design's phase 3 (cached
    patterns, `-I` and `-E` in the shim), not only `participating`. Proposed: stage 2 follows
    phase 3, and `accepts_options` needs only the `lab_free` shape that exists today.
    **Folded:** §7 (one registration seam), §10, §13 item 19.

Minor, folded with the nine. Each is listed with where it went:

- the every-command collision is reported at the selection read, not at bootstrap: settled
  as neither; it is found only when a command's flags are built (§5.4, §9);
- §13 item 13's "the rest are not" predates the out-of-scope ruling: item 13 now names the
  twelve items it covered;
- §6 item 14 should say whether it is breaking: it now says what stops, and §13 item 28
  gives a recommendation, which is the owner's to accept;
- three stale opt-in phrases (§5.2 "any that joined", §5.4 "every command that joins later",
  §12 "declares it accepts them"): each rewritten where it stood;
- "never collide" holds only with a lab or `-E`: §5.4 (twice) and §7;
- the commonest remedy, a lab the project's patterns match, and the silent drop of an
  out-of-scope class's `envvar=` value were unstated: §5.4, §6 item 13, §8;
- whether a `scoped=False` lab-bound command is filtered: it is, §5.4 and §13 item 25;
- flag attachment is per invocation while the root group's command cache outlives one
  in-process call: §5.4, §7, §9, §11.

**Review of the fold, 2026-11-26** (Astra and a fresh Fable; six important findings each,
overlapping). All applied:

- The required arm changed the owner's ruling instead of implementing it, offered a body flag
  whose body never runs, and needed data a TAB does not have: removed. Flags follow
  `participating` alone, and §13 item 22 is the call (both).
- "A class that cannot be described is left out" let completion hide a live flag: a row
  never drops a flag, and §6 item 21 records what that changes (Astra).
- "Contained per class" and "injected by coverage" could not come from a resolver that
  raises on the first failure: one coverage operation over unresolved entries, resolution as
  a second step per registration (both).
- The existing validation reads the root callback's record and is silent without it: it
  takes the selection it is handed, and the preamble's call is kept as the only check for
  commands that never read the selection early (both).
- A spec-only entry check misjudged a single command whose marker overrides its
  registration: settled by making the registration decide for every top-level command, a
  marker counting beneath a group only, so a one-word entry is judged from the registration
  alone and a disagreeing marker on a flattened command is a registration error (Astra).
- A collision report at the selection read would reach listings and commands that do not
  accept: deleted; a collision stops the command being built and nothing else (both).
- "One reader" was false: `selected_lab_names` and `_collect_chain_params` read the root
  parameters today; §7 names them and moves them onto `scope_selection` (Fable).
- Splitting the merge in two, with a copy in the shim, was more than a hint needs: a cache
  reader filters rows and unions them, and `merge_option_params` is unchanged (Fable).
- Minor: the per-invocation test runs in scope, out of scope and in scope again; §9 gains
  the pins for §13 items 24 and 26 and for §6 item 14's collision; §11's count of row
  fields and §12's list of docstrings are corrected.

**Closing check on draft 4, 2026-11-24.** Astra: all three of its findings closed, no open
important finding. Fable: all of its findings closed, no open important finding; four minors,
each one sentence, folded in (the call site names the fields a body-built instance gives; the
snapshot arm of `opts=`; a prepared instance inside a block that touches none of its names; the
pending mark of a context-free command).

**Plan check of stage 2, 2026-11-26** (Astra and a fresh Fable read the stage 2 plan against
this document; the owner ruled on their findings). It changed:

- §5.4, the out-of-scope rule: "an exclusion wins over an inclusion" could not be true of
  `-I b -E b`, which is refused before any command parses; it now says an exclusion wins
  over a lab whose patterns match.
- §5.4, "When an entry is checked": the lifecycle of the check for a registration made
  after startup was unstated; the registry holds a checker the command line sets, and the
  registration call raises.
- §5.5: "each change is made by its own commit, not by the move" and "the move comes last"
  could not both hold; the move keeps every project, and one commit after it makes `run`
  and `test` follow the selection.
- §7: "the completion data of each" promised what a cache cannot hold (a plugin's
  completion function); "no reader is keyed on a command's name" is about flags, not about
  the instruction commands attached beneath `run`.
- §9: the golden is taken under a selection too, and says which commit updates it; the
  scope tests pin the reworded exclusion rule.
- §10: the order and the landing's four commits, to match §5.5.
- §13 item 28: items 14 and 15 were left to the owner; 14 is breaking, 15 is not.
- §6 item 4: the `-n` plan now reads an unset flag as the run does when every project
  overrides the instruction; it was an unlisted difference from 0.20.0.
- §6 item 21, §7 and §9, "a row never drops a flag": they said an enum's choices are absent
  from a row; the cache records what it can represent, choices included.

**Stage 3 rulings, 2026-11-30** (owner). It changed:

- §5.5, "Dry run": a host command with registered classes is served by the shared dry-run
  seam, where the text made it a self-finishing leaf (§13 item 30).
- §8: the scaffold's commented lines are superseded by §10 item 3's four live classes, with
  project-derived names (§13 item 30).

**Stage 4 rulings, 2026-12-01** (owner). It changed:

- §5.3, first ruling: "we either get rid of ctx.options, or make it equivalent to calling
  otto.get_options." It was first made literally equivalent: `ctx.options(Cls)` returned
  `otto.get_options(Cls)`, the values in force whichever context it was called on.
- §5.3, reversed the same day (owner: "Option 3. I mainly just wanted the signatures to match
  and to take a class type. I didn't realize that ctx.options already took an options class
  as an argument."). Why: the context in force is a ContextVar, which a plain
  `threading.Thread` or a `run_in_executor` callback does not inherit, so the equivalent
  `ctx.options(Cls)` silently returned defaults from such a thread where 0.20.0 returned the
  context's own values. Now `ctx.options` reads its own context's record, as in 0.20.0;
  `otto.get_options(Cls)` returns what the in-force context's `ctx.options(Cls)` returns, or
  the class's defaults with no context; one lookup serves both, and the signatures match. The lookup is unchanged;
  docstrings and a test state the rule.
- §8: "Ctx.options should be taught as the primary mechanism for retrieving options." A test
  or an instruction reads with `ctx.options(Cls)`; code with no context in hand reads with
  `otto.get_options(Cls)`.
- §8, the main page's step 2: a test and an instruction read with `ctx.options(Acme)`, where
  the text gave them "the same read" as the hook's `otto.get_options` (ruling 2).
- §5.8: an example that takes the `ctx` fixture annotates it and reads with
  `ctx.options(Cls)`; `otto.get_options` is for code with no context in hand, where the text
  offered it as the way around annotating `ctx` (ruling 2).
