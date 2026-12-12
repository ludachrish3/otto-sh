# Design principles

Recurring rules the codebase holds itself to. They are not aspirations —
each one is enforced somewhere concrete, and a change that violates one
should expect to be challenged in review.

Where "somewhere concrete" is a tool rather than a reviewer, it is listed in
{doc}`quality-gates`: several of the rules below (no module-scope
`otto.config` import under `src/otto/models/`, enforced by
`models-no-module-scope-config-import`; the one-shape-for-outcomes rule) are
ast-grep rules, and that page is the inventory of which conventions have been
converted into gates and which have not.

## Pydantic at the boundary, plain objects inside

External data (lab JSON, settings TOML, environment) is validated exactly
once, by a spec model, at the moment it enters; what circulates inside is
ordinary objects that are never re-validated. Corollary: the shared base,
`otto.models.base` (no otto import, tach `foundation`), never imports the app
graph it describes. ({doc}`subsystems/data-boundary`)

## Customize behavior in code, shape in data

Lab data declares what machines *are* (addresses, menus, profiles,
preferences); code declares what to *do* with them (products, providers,
backends). Products deliberately cannot be declared in lab data — the two
evolve on different clocks and are owned by different people.
({doc}`subsystems/hosts`)

## One registry idiom, symmetric registration

Every extension seam is a {class}`~otto.registry.Registry`: loud duplicates
with origin attribution, did-you-mean lookups, uniform `--list-*` support.
Built-ins live in the same registries and meet the same validation as
third-party entries, so the seams cannot rot unnoticed. ({doc}`subsystems/registries`)

## Dependencies flow through the context

{class}`~otto.context.OttoContext` carries the per-invocation runtime, and
components that want their dependencies visible take a `ctx`. The
context-variable behind {func}`~otto.context.get_context` is plumbing for
the zero-argument convenience accessors — not license for hidden globals.
({doc}`lifecycle`)

## Deterministic lifecycles, no `__del__`

Resources are closed by scopes (each loop's host registry, `async with`,
explicit `close()`), never by garbage collection. `__del__` was removed deliberately;
teardown must be orderly and observable — containers close before their
parent's connection, sessions drain before sockets. ({doc}`lifecycle`,
{doc}`subsystems/docker-hosts`)

## The CLI edge is lazy and unbrickable

`import otto` is lazy (PEP 562); `otto --help` imports zero subcommand
modules; shell completion's fast path runs zero user code; a malformed
`settings.toml` or broken init module degrades to a framed warning, never a
traceback before argv parsing. A deterministic import-budget guard in the
test suite keeps startup cost from regressing. ({doc}`subsystems/registries`,
{doc}`lifecycle`)

## Input rules live in the library entry point

Every rule about a verb's inputs lives in the library entry point that
takes them: in the class's `__post_init__` (or validators) when the inputs
are an options class, and as leading validation when they are parameters.
That `__post_init__`/validator hook is pure: no I/O, no project config.
Preflights that need the filesystem or the configuration live in a library
`prepare_*` function with a check-only mode the CLI's `--dry-run` uses. The
CLI parses, completes, constructs the library's object directly from parsed
flags, calls, and translates the library's field-named errors into flag
spellings at one site ({func}`~otto.cli.invoke.usage_error_from`). It holds
no rule of its own.

The container follows the existing library API, never the verb: a bundle
that is stored or passed around with cross-field rules is a class
({class}`~otto.suite.run.RunOptions`, the `@otto.options` classes); a
function with a handful of arguments keeps keyword arguments and validates
first. A dataclass invented only to host a hook is a smell.

A verb that composes another library composes it inside its own library
function ({func}`~otto.suite.run.run_tests` calls the public coverage
functions), never in the CLI leaf, or a Python caller loses the step; the
other verb's CLI becomes a short sequence of the same public calls.
({func}`~otto.suite.run.prepare_run` is the preflight example; see
{doc}`../extend/python-library`'s "Preflight" section.)

## Fail loud, fail framed

No silent fallbacks: unknown registry names error with suggestions rather
than guessing; coverage stops on counter/build mismatch with the fix in the
message rather than emitting a plausible-but-wrong report; an unreachable
host is an error naming the host, not a skipped test. Graceful degradation
is reserved for *listing* paths (help, completion); *dispatch* fails loud.

## Outcomes have one shape

Public API returns a {mod}`otto.result` family value, raises, or returns a
documented plain scalar — never a bare `Status`, which strands the caller
with a verdict and no exit code, command, or output. Exit codes are
*derived* from results at one seam (the leaf-invoke wrapper), so the CLI has
no exit-code logic of its own to drift.

The returns half is enforced by an ast-grep rule. The raises half is a
NAMING rule, not a raising rule: every exception otto *defines* is an
{class}`~otto.errors.OttoError` (a test sweep enforces that), while an
ordinary rejected argument is still a bare `ValueError`. So `except
OttoError` asks "was this otto's own named failure?", not "did otto raise?".
({doc}`utilities/results`)

## Logging: most-restrictive wins, and only for command I/O

Sensitivity composes by `max`: if either the host or the call says `QUIET`
or `NEVER`, the stricter mode holds. And {class}`~otto.logger.mode.LogMode`
gates command echo/output only — never warnings or errors, so silencing
chatter can't hide failures. ({doc}`utilities/logging`)

## One event loop, stateless strategies

Concurrency is asyncio only — no thread pools mixed into the loop; fan-out
uses `exec`/`gather` with per-host error isolation. Strategy objects
(command frames, binary loaders, filesystems) are small stateless values a
session or host *holds*, keeping them unit-testable without live hardware.
({doc}`subsystems/hosts`)

## Fan-out goes through one helper

A *fan-out* is a set of independent awaits otto could run in any order: one
call per host, one transfer per file, one dial per port. Every one of them
awaits through `otto.fan_out.fan_out`, the only reader of the run's
`concurrency` setting ({doc}`../cli/concurrency`): on, the branches run under
`asyncio.gather`; off, each is awaited before the next starts. No site reads
the setting or picks between the two itself, so the switch reaches every
fan-out or none. A per-call `concurrency=` is `bool | None`: `None` follows
the run, an explicit value wins. `otto.gather` is the helper under
`asyncio.gather`'s signature, for instruction and test code, and
`Results.gather` awaits through it too.

Tasks that run *alongside* their caller are not fan-out and stay concurrent:
a session's reader, a monitor loop, a tick's sleep, a progress display, a
join of tasks already cancelled. So does cleanup, which closes a run's hosts
together under the one teardown deadline. So do races against a deadline or
a signal, and helpers that start a task and return it. Each such
`asyncio.gather`, `create_task` and `ensure_future` is named, with its reason,
in `tests/unit/test_fan_out_sites.py`, which fails on a new one that is
neither named there nor moved onto the helper.

Time limits are per branch (a command's timeout, a dial's timeout) and are
never scaled by the mode. A limit over a whole fan-out is sized for its
branches run one after another.

## Speak existing conventions

Where an established tool has trained users, otto follows: exit codes are
ssh-like (`255` = never ran, otherwise the shell's retcode); test semantics
are pytest's, not a reinvention; tests and instructions share option
classes registered for the commands they name; JSON/TOML field names are
`snake_case`, matching the Python they become. ({doc}`utilities/results`, {doc}`subsystems/execution`)

## Documentation is part of the change

Public behavior ships with docs and doctests: pure functions carry `>>>`
examples that run in CI, markdown examples run through the Sphinx doctest
builder, and the nitpicky, warnings-as-errors docs build means a renamed
class breaks the build rather than the reader. (See
{doc}`../contributing`.)
