---
name: otto-instructions
description: "Write or fix an otto instruction: an async function registered with @instruction that becomes an `otto run <name>` command, its flags and options class, and the host calls it makes (get_host, all_hosts, host.run, host.exec). Use when a project has .otto/settings.toml or code does `from otto.instructions import instruction`, or the user asks for a new `otto run` command. Not for test options (otto-tests), settings.toml or OTTOPATH (otto-projects), or lab files and hosts (otto-labs)."
---

# Writing an otto instruction

<!-- skill:preamble -->

## The common path, step by step

The example project is `acme`: `OTTOPATH` lists it, its lab is `bench`, and the
built-in `local` host serves every step, so nothing remote is needed. In the user's
project, swap in its own names: `otto --list-labs` shows its labs and
`otto run --list-instructions` its instructions.

### 1. Put it in an init module

Its `.otto/settings.toml` names the directory and the module:

<!-- skill:file docs/examples/agent-skills/.otto/settings.toml lines=1-6 -->

The instruction goes in `pylib/acme_instructions/__init__.py`, or in a module that
file imports. A new module of its own must be added to `init` (for example
`init = ["acme_instructions", "acme_more"]`).

**Mistake: the module is not reached from `init`.** The command is simply missing.
`otto run --list-instructions` (needs no lab) and `otto run --help` show what is
registered; add the module to `init` or import it from one that is.

### 2. Write the function

<!-- skill:file docs/examples/agent-skills/pylib/acme_instructions/__init__.py -->

(`acme.parse` is the project's own module under `pylib/`.) The function name,
underscores turned to dashes, is the command unless `@instruction("name")` gives
one: `acme-disk`, `acme-hello`. Always call the decorator, `@instruction()`: the
bare `@instruction` is a `TypeError`. The docstring's first line is the command's
help. A parameter annotated `OttoContext` is handed the
run's context and is not a flag; every other parameter is a flag.

**Mistake: a plain `def`.** It is refused when the init module loads, and then
every command of the project refuses to run:

<!-- skill:fact async-def -->
<!-- skill:capture skills-mistake-sync-instruction lines=2-3 -->

Fix: `async def`, even with nothing to await.

<!-- skill:fact no-blocking -->
<!-- skill:fact result-exit-code -->
<!-- skill:derived docs/setup/writing-instructions.md#defining-an-instruction sha=c0c8246378ee -->
**Mistake: blocking the event loop.** `async def` is not enough: a bare
`subprocess.run(...)` or `time.sleep(...)` freezes the run and Ctrl-C does nothing
until it ends. Lab commands go through `await host.run(...)`; local blocking work
goes in `await asyncio.to_thread(fn, *args)`.

Return `None`, or a `Result` (what `host.run` returns): a returned `Result`
sets the exit code, so a failed one makes `otto run` exit non-zero. `None` prints
nothing.
<!-- skill:end-derived -->

### 3. Reach hosts

<!-- skill:fact host-accessors -->
<!-- skill:derived docs/setup/writing-instructions.md#accessing-hosts sha=ae2748dbea9a -->
Hosts come from `otto.lab`, never from a parameter: `get_host("router1")` for one
host by id, `all_hosts()` for every host in the run's fleet, narrowed with
`all_hosts(filter=lambda h: h.id.startswith("router"))` or `pattern=re.compile(...)`
(a whole-id match). `ctx.get_host(id)` is the same call when you have `ctx`.
<!-- skill:end-derived -->

<!-- skill:fact local-not-in-fleet -->
<!-- skill:derived docs/setup/selecting-hosts.md#what-the-fleet-holds sha=0399c5dc3f2a -->
**Mistake: expecting `local` from `all_hosts()`.** The fleet helpers (`all_hosts`,
`run_on_all_hosts`, `do_for_all_hosts`, all in `otto.lab`) leave out `local` and
container hosts; pass `include_local=True` to add `local`. `get_host("local")`
always works.
<!-- skill:end-derived -->

<!-- skill:fact empty-walk -->
<!-- skill:derived docs/setup/selecting-hosts.md#allow-empty sha=771d82f5a4c5 -->
**Mistake: assuming a selection found something.** A filter or pattern that matches
no host is not an error: the loop body never runs and the fan-out helpers return
`{}`. When the step needs at least one host, pass `allow_empty=False`; the walk then
raises `EmptySelectionError` (from `otto.lab`) naming what emptied it.
<!-- skill:end-derived -->

<!-- skill:fact run-vs-exec -->
<!-- skill:derived docs/extend/async-patterns.md#when-to-use-run-vs-exec sha=bf9bfb69ed97 -->
`await host.run(cmd)` uses the host's one persistent shell: `cd` and exported
variables carry over to the next `run`, and a list of commands runs in order.
Gathered `run` calls on one host take turns on that shell, each getting its own
result, so they do not run at the same time. `await host.exec(cmd)` takes a session
of its own with no shell state carried over, so independent commands can run at the
same time through `otto.gather(host.exec("a"), host.exec("b"))`. Write `otto.gather`,
not `asyncio.gather`: it takes the same arguments and follows the run, so
`otto --no-concurrency` runs the calls one after another. `Results.gather(...)` does
the same and returns one `Results` for the lot.
<!-- skill:end-derived -->

<!-- skill:fact result-only-truthiness -->
<!-- skill:derived docs/overview.md#results sha=ff4fb0699af8 -->
`host.run(...)` returns `Results`, one entry per command: `.only` is the single
entry (an error if more than one command ran), so `(await host.run("uname -r")).only.output`
is its text. A result is truthy when it succeeded, whatever its output: `if not result:`
is the failure check. `host.exec(...)` returns one result, read as `.output`.
<!-- skill:end-derived -->

### 4. Add flags

<!-- skill:fact options-three-ways -->
<!-- skill:derived docs/setup/writing-instructions.md#options sha=2afb512042d1 -->
Flags reach an instruction three ways:

- **Its own parameters**: `async def hello(name: str = "world")` takes `--name`.
  Use `Annotated[str, typer.Option(help="...")]` for help text.
- **Its own options class**: `@instruction(options=MyOpts)` (with `@otto.options` on a
  class `MyOpts` and no `verbs=`) puts its fields on this one command and passes the
  filled instance to the parameter annotated `MyOpts`.
- **A registered options class**: `@otto.options(verbs=[...])` in an init module; the
  instruction takes `ctx: OttoContext` and reads `ctx.options(Cls)` (without a `ctx`,
  `otto.get_options(Cls)`). `verbs=otto.EVERY_VERB` puts the flags on every command.
<!-- skill:end-derived -->

The example's registered class, on `otto test` and on `otto run acme-disk` only:

<!-- skill:file docs/examples/agent-skills/pylib/acme_instructions/options.py -->

<!-- skill:fragment options-rule -->

<!-- skill:fact flag-names -->
<!-- skill:derived docs/setup/options-classes.md#a-project-wide-option sha=12d7943cad6b -->
A parameter or field `show_env` is the flag `--show-env`: underscores turn into
dashes, and a `bool` becomes the pair `--show-env/--no-show-env`.
<!-- skill:end-derived -->

**Mistake: the flag after the wrong word.** `otto --lab bench run acme-disk --acme-mount /data`:
the instruction's flags follow its name; `--lab` precedes `run`.

### 5. Check it without touching a device

<!-- skill:capture skills-run-dry -->

The dry run builds the command, validates the options and contacts no host; it lists
the options' values. Running an instruction needs a lab (`--lab` or `OTTO_LAB`),
even one that only uses `local`. Then run it for real without `-n`.

## Done when

- [ ] `otto run --help` lists the command (dashes, not underscores):

<!-- skill:capture skills-run-help lines=29-30 -->

- [ ] `otto --lab <lab> -n run <name>` exits 0 and shows the plan, options included.
- [ ] `otto --lab <lab> run <name> --help` shows each flag you added.
- [ ] Without `-n` it does the work and exits 0.

## Where to look in the source

`@instruction` (name, `options=`, the async rule):
<!-- skill:pointer otto.instruction_catalog:instruction span=60 -->

`all_hosts` (`filter=`, `pattern=`, `include_local=`, `allow_empty=`):
<!-- skill:pointer otto.fleet:all_hosts span=60 -->

`get_host`, and what it raises for an unknown or out-of-scope id:
<!-- skill:pointer otto.fleet:get_host -->

`Results.only`:
<!-- skill:pointer otto.result:Results.only -->

`ctx.options`:
<!-- skill:pointer otto.run_context:OttoContext.options -->

Further reading: https://otto-sh.readthedocs.io/en/stable/setup/writing-instructions.html
