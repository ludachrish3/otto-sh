# Quality gates

otto is checked by a dozen small tools rather than one large one, split
across two languages that do not have the same tooling available. This page
is the inventory: what kind of check exists, which tool performs it on each
side, and — the half that keeps such a list from decaying into trivia —
what actually *runs* it.

It is deliberately about **gates**: checks a machine fails you for. otto's
recurring rules live in {doc}`principles`, its test taxonomy in
{doc}`testing`, and the "what do I type" table in {doc}`../contributing`.
This page is the seam between them, and its editorial rule is at the bottom.

## What checks what

Rows are kinds of check; the two columns are the two languages. A cell
reading `— none today` is a **gap**: the check is meaningful for that
language and nothing performs it. A bare `—` means the check does not apply
on that side.

| Kind of check | Python | TypeScript |
| --- | --- | --- |
| Lint rules | `ruff check` (`select = ["ALL"]`, minus a documented ignore list; `raises-extend-require-match-for` extends PT011 to pydantic's `ValidationError`, so a raises-check must name the field or constraint it means — with `extra='forbid'` models, a bare raises passes on *any* rejection) | `biome check --error-on-warnings` |
| Formatting | `ruff format --check` | Biome — the *same* command (rules + format + **assists**) |
| Type checking | `ty` (pinned exactly; the version is the `ty` entry in `pyproject.toml`'s dev group and `uv.lock`) | `tsc --noEmit` via `scripts/typecheck_web.sh` (vendored Untitled UI diagnostics filtered) |
| Unused code / deps | ruff (`F401`, `ARG`, …) | `knip` — unused files, exports, dependencies |
| Module layering | `tach` against `tach.toml` (role layers, every dependency declared) + the import-string audit | — none today |
| Scoped pattern rules | `ast-grep` against `.ast-grep/rules/` — forty-five Python rules | `ast-grep` — four rules (`no-plan-coordinates-ts`/`-tsx` over `web/src/**`, `no-bare-digit-textcontent-ts`/`-tsx` over web test files) |
| Import cost | `scripts/import_budget.py` — per-surface, per-interpreter file-operation ceilings (whole process tree, strace-counted) and target ratios to `otto --version`; `scripts/import_budget_delta.py` — the delta against the previous tag, per pull request in CI (the required job `import-budget` over its `import-budget-delta (<minor>)` legs) and in the release (`make budget-delta`); import bans in `ast-grep` and `tests/unit/test_import_contracts.py` name the edge | — (knip covers dependencies only) |
| Tests | `pytest` (+ `xdist`, `repeat`, `hypothesis`) | `vitest`, run under `build_web_no_warnings.sh`: any stderr output fails (see *Built-bundle gates*) |
| Coverage floor | `coverage.py` / `pytest-cov` — combined line+branch totals (`.coveragerc` sets `branch = true`): 96 for the full local run (96 since 2026-11-11, from 95.5; 96.92 % measured at 0.20.0), 94.75 for the hostless CI slice, judged on the fold of the primary's sessions (96.43 on the landing's pull request, run 41596661346, against the 94.75 floor; both pinned as codified minimums by `tests/unit/test_coverage_floors.py`, which also pins the branch setting) | `@vitest/coverage-v8` for the unit floor; the browser leg is folded in by `monocart-coverage-reports` and the merged report gated by `nyc` |
| Browser e2e | `pytest-playwright` — two suites (monitor dashboard, coverage report), three engines each (Chromium, Firefox, WebKit) | (same lane — `OTTO_TS_COVERAGE=1` arms CDP V8 collection under `make dashboard` only; the bundle-filter **drift guard** runs at configure time in every lane, armed or not — `tests/_fixtures/_ts_bundle_filter.py`) |
| Installed package | `make wheel-smoke` (`nox -s wheel_smoke wheel_smoke_floors`, CI's `wheel-smoke` job, and the release build) — the built wheel over the runtime dependencies alone, locked and then with every direct dependency pinned to the minimum `pyproject.toml` declares ([#1181](https://github.com/ludachrish3/otto-sh/issues/1181)), no dev group, nothing from `src/`; `scripts/wheel_smoke.py` imports every module, runs every third-party import statement in otto's source, and runs `otto test` with pytest's plugin autoload on and off. The one lane that runs otto as a user installs it ([#593](https://github.com/ludachrish3/otto-sh/issues/593)) | — |
| Cross-language contract | `tests/_fixtures/covapp_contract.json`, asserted from both sides; `types.gen.ts` **and** `export.gen.ts` codegen + `git diff --exit-code` | (same two mechanisms) |
| Vendored source | — (nothing vendored) | `scripts/check_untitledui_hash.sh` — did *we* edit it; `scripts/check_untitledui_drift.sh` — did *upstream* |
| Built-bundle gates | — | `build_web_no_warnings.sh` (any stderr output fails; it also wraps every other web/ npm script a gate runs — vitest, Biome, knip, the coverage reporters), `check_airgap.sh`, `check_brand_tokens.sh` |
| Docs | `sphinx-build -E -a -W` (clean rebuild), `doc8`, Sphinx doctest, `scripts/lint_markdown_doctests.py`, `--doctest-modules` over `src/otto` | — |

### The empty cell is the honest answer

TypeScript has **no module-layering gate**. `tach` validates otto's Python
module dependency contracts against `tach.toml`; `web/` has nothing that
does this. knip is the closest tool in the box and it is not the same
check — knip finds code nobody imports, `tach` finds code the wrong module
imports. Writing knip into that cell would produce a page that reads true
and is not, which is the failure mode this whole page exists against.

`tach.toml` is a hand-maintained **ratchet baseline**: every known-bad edge
is listed with a `DEBT:` comment explaining it, and the list may only
shrink. `tach sync` is forbidden as a fix — it rewrites the file and strips
every comment, converting a documented debt list into a blessed one.
The gate runs `tach check --exact`, so the file cannot drift the other way
either: a declared edge that no import uses fails, and leaves `tach.toml`
with its last import. What the file declares is the import graph, not a
superset of it. {doc}`modules` draws that graph, redrawn from `tach.toml`
on every docs build.

`tach.toml` sets `forbid_circular_dependencies = true`, so `tach check`
refuses an import cycle as well as an undeclared edge. The declared graph has
none.

`tach.toml` also declares otto's role layers, from `foundation` at the
bottom to `entry` at the top, and sets `layers_explicit_depends_on = true`.
A module may import its own layer and the ones below it, and only through an
edge its `depends_on` lists: without the switch, tach lets any import into a
lower layer through undeclared. Every module spells its `depends_on`, `[]` for
one that imports no other, because tach reads a missing list as "may import
anything"; the module graph reader refuses an entry without one, so the docs
build fails on it. Every module carries a layer:
`tests/unit/test_tach_layers.py` fails on a module outside an import cycle
that has none, and with no cycle that is any module. The same test fails on a
file no tach module owns (tach checks none of its imports), and on a file a
facade's module owns besides its facade: the root package `otto` is a module,
so a new file would otherwise join it unnoticed. The switch's meaning is tach's, and the `tach`
floor floats, so `scripts/tach_layer_canary.py`, a `lint-arch` and
`nox -s lint` leg, runs the installed tach on a throwaway project and fails if
an undeclared downward import stops being refused.

tach checks the imports between modules, not between the files of one.
`otto.monitor` holds both the monitor service and `live.py`, the lab-aware
runner its facade exports, and only the runner may read the run's lab, projects
and tunnels.
[`tests/unit/test_monitor_service_reads_no_lab.py`](https://github.com/ludachrish3/otto-sh/blob/main/tests/unit/test_monitor_service_reads_no_lab.py),
a `lint-arch` leg, keeps the modules that read the run, and the runner itself,
out of every other file under `otto/monitor`, at any depth; its docstring names
each banned module and why. It counts every import tach counts, in every
spelling, and skips only the body of an `if TYPE_CHECKING:` or
`if typing.TYPE_CHECKING:` block, never an `elif`. It also reads the literal
import strings below with the string audit's reader, because the audit judges
only a string that crosses tach modules. Where tach skips code that runs, such
as that block's `else` branch or a literal import string, the test is
stricter; its docstring lists each such case. That claim is about the
installed tach, so `scripts/monitor_boundary_tach_canary.py`, a `lint-arch`
and `nox -s lint` leg beside the layer canary, runs every one of the test's
fixtures through it and fails if tach counts one the test skips, or skips one
the test says it counts.

tach reads `import` statements only, and otto also imports by string: a
package facade's lazy table, a registry's `Ref(target="pkg.module:attr")`, a CLI
command's `register_cli_command` loader, and `importlib.import_module`.
`tests/unit/test_dynamic_import_audit.py` parses `src/otto` for every such
string, and refuses a spelling it cannot read (an aliased import, `Ref` passed
as a value, a write to a lazy table outside its literal). One whose target lies
outside its own tach module is an edge tach cannot see, and each is listed with
its class. A string edge may not point up the layers, and string and static
edges together may not close a cycle the static graph does not already have.
The few transitional exceptions are listed with the change that removes them,
and that list only shrinks: a pinned copy of it as it landed fails a row added,
or an expiry pushed later, until a spec amendment approves it. A target
computed at run time cannot be read, so each site that computes one is listed
with its class, and a new site fails until someone reads it.

### The ast-grep rules

`.ast-grep/rules/` holds forty-nine rules (forty-five Python, four
TypeScript) — forty-eight at `severity: error`,
plus one deliberate `severity: warning` review prompt
(`no-awaited-close-in-finally`, below). The scan roots
are `src/otto web/src tests scripts` — tests/ joined in the test-infra remediation
(2026-08-06) so that *test-suite* pattern rules can exist, and scripts/ joined
with `typer-internals-through-adapter` — and the
discipline that keeps that widening safe is that every rule carries an
explicit `files:` scope; a rule scoped to `tests/**` must also ignore the
fixture projects (`tests/project1..project3`, `project_broken`, `project_e2e`) and
`tests/firmware`, which are user-example input data:

| Rule | Scope |
| --- | --- |
| `asyncio-subprocess-through-loop-api` | `src/otto/**` — the rule's `message:` says why |
| `asyncssh-through-host-import` | `src/otto/**` minus `src/otto/host/_asyncssh.py` — every runtime import of asyncssh goes through that module, which holds asyncssh's import-time library lookup to the linker cache, so no command runs gcc and ld to look for liboqs; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/asyncssh-through-host-import.yml) |
| `backend-construction-through-entry` | the orchestration modules that load labs, inventory, creds, reservations and power and build hosts' connections — a built-in backend's constructor is called only inside its registered factory (a function with a parameter annotated `Configured[...]`), so a backend registered over the built-in's name is what gets built; bounded, and the replacement differential is the real guard; see {doc}`subsystems/registries` and [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/backend-construction-through-entry.yml) |
| `backend-no-name-dispatch` | the modules that dispatched on a configured backend's name, and the five configured seams' registry modules — no `==`, `!=` or `in` against `"json"` or `"none"`: a replacement registered under the name is not the built-in; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/backend-no-name-dispatch.yml) |
| `builtin-registers-by-reference` | `src/otto/**/*.py` — a registration that runs at import must hand the registry a `Ref`, unless the file defines the registry; see {doc}`subsystems/registries` and [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/builtin-registers-by-reference.yml) |
| `cli-command-no-module-scope-heavy-import` | `src/otto/cli/**` minus `remote_completion.py` — an import ban; see [Import bans](../contributing.md#import-bans) |
| `compose-command-through-builder` | `src/otto/**/*.py` — a `docker compose` command is never spelled by hand (`["docker", "compose", ...]`); `otto.docker.compose.compose_command` is the one builder, where quoting, the `-f` order and the `sh <launcher>` prefix live; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/compose-command-through-builder.yml) |
| `coverage-git-through-gitio` | `src/otto/coverage/**`, `src/otto/cli/cov.py` |
| `error-render-through-helper` | `src/otto/**` — explicit since tests/ joined the scan roots (it always meant shipped renderers) |
| `lazy-getattr-no-write-back` | `src/otto/**/__init__.py` that assign a `_LAZY_*` table — the resolver writes nothing back into the module, so the drift guard `tests/unit/test_lazy_packages.py` (which also requires `__getattr__`, `__dir__` and a literal-list `__all__`) sees every name through the table; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/lazy-getattr-no-write-back.yml) |
| `lazy-package-init-stays-lazy` | every `src/otto/**/__init__.py`, lazy table or not — an import ban; see [Import bans](../contributing.md#import-bans) |
| `models-no-module-scope-config-import` | `src/otto/models/**` |
| `no-adhoc-registry` | `src/otto/**/*.py` minus `otto/registry.py` — a registration-shaped function (`register_*`, `add_*`, `subscribe*`, `*_provider`, or one the module applies as a decorator) never writes a plain UPPER_CASE dict, list or set; entries go in an engine table; see {doc}`subsystems/registries` |
| `no-awaited-close-in-finally` | `src/otto/**` — the one `severity: warning` rule, BY DESIGN never promoted: a `.close()` in a `finally` is either cleanup (wrap it in `teardown_step`) or the operation's own completion (leave it and say so at the site), and only a reviewer can tell which; the landing triage wrapped eight sites and recorded one legitimate (`RemoteHost.close`'s transport chain, whose loud-failure contract the close-chain sweep pins — it carries the rule's one `ast-grep-ignore`) |
| `no-awaited-exec-in-finally` | `src/otto/**` — a bare `finally:` awaiting a remote command replaces the body's real exception with transport noise (the docker staging `rm -rf` pair was the motivating shape); "bare" is literal: an await under any `with` inside the finally is exempt, because the sanctioned fix IS `teardown_step`'s with-wrapper |
| `no-bare-digit-textcontent-ts` / `no-bare-digit-textcontent-tsx` | `web/src/**/*.test.ts` / `web/src/**/*.test.tsx` — `expect($A).toContain("<entirely 1-2 digits>")` is unconditionally true against text that also embeds a timestamp, version, or line number (17 sites at adoption, every one satisfiable by incidental digits in the same node — the page-meta's `generated_at`, a line number, or a percentage); assert the labelled fragment ("4 contexts") or an exact `toBe` on the addressed cell. Split in two because a `tsx` rule never sees `.ts` files; the receiver is ANY expression because offenders bind `textContent` to a variable first |
| `no-bare-runtimeerror-in-libraries` | `src/otto/link/**`, `src/otto/tunnel/**`, `src/otto/docker/**`, `src/otto/host/transfer/**` — four packages signalled unreachable-host, command-failed and structural-refusal through one stdlib type, so no consumer could tell them apart; 37 sites converted to `otto.host.errors`' pair, package domain classes, or `ValueError` in the wave that landed the rule |
| `no-bare-status-return` | `src/otto/**` |
| `no-branching-on-import-state` | `src/otto/**/*.py` — no read of `sys.modules` (`in`, `.get`, a read subscript, a view method, iteration) decides behaviour; writes that install or evict a module pass; see [Never branch on import state](../contributing.md#never-branch-on-import-state) and [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/no-branching-on-import-state.yml) |
| `no-cli-import-outside-cli` | `src/otto/**` minus `src/otto/cli/**`, `src/otto/__init__.py` and `src/otto/_shim.py` — an import ban: the CLI projects the libraries, and no library reaches up into it; see [Import bans](../contributing.md#import-bans) |
| `no-exit-status-through-helper` | `src/otto/**` minus `src/otto/host/exit_status.py` and `src/otto/result.py` — no comparison of a `retcode` with `-1`: whether a command gave no exit status (its timeout killed it, or it never ran) is asked of `otto.host.exit_status.gave_no_exit_status`, the one reader |
| `no-handrolled-deadline-poll` | `src/otto/**` + `tests/**` minus fixture projects — poll-until-deadline grew 21 copies in three incompatible shapes with divergent expiry behavior; `otto.utils.wait_for` / `wait_for_async` is the one spelling, and expiry always raises (silent expiry is the defect class); `src/otto/host/shell_liveness.py` is ignored as the sanctioned fused probe-response primitive |
| `no-hand-typed-time-cap` | `src/otto/**` minus the function `bounded_command` — a time cap on a command for a host is spelled by `otto.host.userland.bounded_command`; a `timeout` typed by hand keeps its command out of reach of otto's Ctrl-C and of a hang-up |
| `no-hidden-cli-options` | `src/otto/**` — no `hidden=`: a removed option or command is deleted, never hidden from `--help` |
| `no-junit-record-fixtures-in-tests` | `tests/**` minus fixture projects — no test requests `record_property`, `record_xml_attribute` or `record_testsuite_property`; a diagnostic goes in the assertion's message |
| `no-number-from-command-value` | `src/otto/**` — no `int()` or `float()` over a command's stripped output; a number a command returned is read with `otto.host.value_reader.read_value`, which names the command and the text it could not read |
| `no-parents-arithmetic-in-tests` | `tests/**` minus fixture projects — `Path(__file__).parents[N]` encodes the file's own depth, so moving the file silently re-anchors every path built from it; import `TESTS_ROOT`/`CHECKOUT_ROOT` from `tests/_fixtures/paths.py` (the one sanctioned derivation point) |
| `no-plan-coordinates` | `src/otto/**` |
| `no-plan-coordinates-ts` / `no-plan-coordinates-tsx` | `web/src/**` |
| `no-raw-started-poll` | `src/otto/**` + `tests/**` minus fixture projects — polling a started flag without a task-death guard turns a startup failure into an infinite hang; `MonitorServer.wait_started()` is the readiness API (its event is set on success AND failure, re-raising the recorded cause), and the wave retired every `noqa: ASYNC110` whose justification was "no event source available" |
| `no-registry-subclass` | `src/otto/**` minus `otto/registry.py` — no class subclasses `Registry`, `BackendRegistry`, `Subscription` or `RegistryView`, bare, subscripted or module-qualified; an aliased import is the AST binding scan's (`tests/unit/registry/test_registry_binding_scan.py`) |
| `no-retry-marker-in-otto-tests` | `tests/**` minus fixture projects — the first tests-scoped rule; fully armed (its one ratchet ignore died with the hop-transfer flake fix) |
| `no-short-deadline-in-tests` | `tests/**` minus fixture projects — a `deadline=` or `teardown_deadline=` float literal between 0 and 1 bets the machine reaches the state under test before it expires; pass `LONG_DEADLINE` and expire it on cue with `stepped_loop_clock()`, see {ref}`testing-stepped-clock` |
| `no-stripped-command-value` | `tests/**` minus fixture projects — no `.strip()`, `.rstrip()` or `.lstrip()` on a command's `.output` (also `str(...)` and `(... or ...)` forms, f-strings included): a strip hides the stray bytes the exact-output contract exists to catch (#711 hid behind one); assert the exact output, see {ref}`command-output-contract`. A strip that must stay carries `# ast-grep-ignore: no-stripped-command-value -- <padding source>`; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/no-stripped-command-value.yml) |
| `no-tick-count-in-a-wall-clock-window` | `tests/**` minus fixture projects — the rule's `message:` says why |
| `no-tuple-return` | `src/otto/**` |
| `otto-subprocess-env-through-helper` | `tests/**` minus fixture projects — a local `COVERAGE_PROCESS_START` dict is a fork of the subprocess env dance, and every fork that ever existed dropped the `-p no:tach` #193 scar key first; `tests/e2e/_otto_subprocess.py` is the one home |
| `pydantic-models-through-ottomodel` | `src/otto/**/*.py` — a model subclasses `OttoModel`, never pydantic's `BaseModel`/`RootModel` directly, and no `TypeAdapter`, `create_model` or `.model_rebuild()` runs at import, so no `BaseModel` schema builds before first use (pydantic dataclasses are not covered); see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/pydantic-models-through-ottomodel.yml) |
| `registry-overwrite-only-approved` | `src/otto/**/*.py` — no literal `overwrite=True`: otto's own registrations never replace an entry, and a wrapper forwards its caller's flag |
| `typer-exit-outside-cli` | `src/otto/**` (CLI exempt) |
| `typer-exit-raises-must-assert-code` | `tests/**` minus fixture projects — a bare `pytest.raises(typer.Exit)` passes on the default exit code 0 ("failed successfully"); the rule forces binding the excinfo, and the bound form's exit-code assert is what actually pins refusal |
| `typer-internals-through-adapter` | `src/**`, `tests/**` and `scripts/**` minus fixture projects and the two adapters, `src/otto/config/_typer.py` and its test-only twin `tests/_fixtures/typer_internals.py` — no reach into Typer's private internals: a `typer._*` import (`if TYPE_CHECKING:` included), an underscore name of any typer module (imported, as an attribute, or through `getattr`/`setattr` or a patch call), an aliased typer import, or a dotted typer path with a private component in a non-prose string (`"typer.testing._get_command"` as a `mock.patch` target, an `importlib.import_module` argument). Typer may change them in any release (0.29 deleted two that otto imported), so a move breaks one file; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/typer-internals-through-adapter.yml) |
| `verb-marks-through-resolver` | `src/otto/**/*.py` minus `src/otto/utils.py` (the decorators) and `src/otto/cli/expose.py` (the resolver) — a host verb's `__cli_*__` marks are read with `otto.cli.expose.verb_marks` and set only by `@cli_exposed`/`@cli_hidden`, and a command callback's marks go through the constants in `otto.cli.invoke`; reading a marker off one function misses what an override inherits and takes a `functools.wraps` copy for a promise; see [the rule's `note:`](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/verb-marks-through-resolver.yml) |

Two carry a mechanism worth knowing about.

**`no-tuple-return` ships with a baseline that is not zero.** It bans a bare
`tuple[...]` in the *outermost* return position of a public function —
`-> tuple[A, B]` fires, `-> list[tuple[str, T]]` does not, because a tuple
inside a container is the `dict.items()` idiom and not a crammed return.
Eighteen suppression sites existed when it landed, each carrying an inline
`# ast-grep-ignore: no-tuple-return` beside a `# DEBT(no-tuple-return)` or
`# PERMANENT(no-tuple-return)` marker and a one-line reason — twelve debt,
six permanent. `tests/unit/test_tuple_return_debt.py` is the other half; its
PERMANENT and DEBT tables are the live count, keyed by `(module, function)`,
so the two ABC implementations of `host/binary_loader.py::check_loaded` share
one key. Only a contract otto does not own is permanent: the pytest hook and
the sqlite parameter row. Every other entry is debt and names its fix: a small
class with named fields (a frozen dataclass, or a NamedTuple where the value
must stay hashable or ordered), or a list for a collection of similar items.
The two gates pin each other: adding a site fails ast-grep, and fixing a site
without deleting its entry fails the test. That second half is what a
count-based ratchet cannot do — it makes the list keep *describing the tree*, rather
than merely bounding it.

The ast-grep half matches *text* on the annotation, which bounds it two
ways, and the asymmetry between them is the instructive part. It cannot see
through a type alias (`Pair = tuple[int, str]`; `-> Pair` is invisible) —
and that limit is hypothetical: no such alias exists in `src/otto`, and the
fix for one would be to inline it. It also could not, as first written, see
a *quoted* annotation — and that limit was live. otto bans
`from __future__ import annotations` (it trips Sphinx `-W`), so a quoted
string is the only forward-reference spelling available and 125 return
annotations under `src/otto` use it; the rule's own motivating defect,
`discover()`'s pre-refactor signature, was
`-> "tuple[OttoEnvSettings, list[Project], list[BootstrapError]]"`. The regex
now admits one optional leading quote. The limit worth writing down was the
one nobody had thought to write down — which is why the pytest half matters:
its `_sites()` walks the real AST and strips quotes, so it was never blind
to the quoted form, and the composite gate held while one half did not.

**`no-plan-coordinates` is three files because one would not have worked.**
It bans references to SDD plan coordinates (`Task 12`, `Plan 5a`, `plan §`,
`review finding F3`) in shipped comments and docstrings — the plans are
purged at merge, so such a citation is a dangling reference the moment it
ships. The split is not stylistic: ast-grep's `language: tsx` matches
`.tsx` files **only**, and most of `web/`'s coordinates lived in `.ts`
(`data/*.ts`, `charts/options.ts`, `topo/layout.ts`). A single `tsx` rule
would have shipped as a gate that cannot fire over the majority of its own
subject matter.

That gate has **documented limits**, recorded in all three rules' `note:`
fields and owed follow-up work (`todo/churn-review-remaining-work-2026-08-05.md`
§1c). Five spellings it does not catch: plural `Tasks 4-6` (the `s` breaks
`Task\s+\d+`), letter `Plan C` (the alternation requires a digit),
lowercase `chaos plan 3` (the alternation is case-sensitive),
`task-12-report.md` or `pre-Task-11` (hyphenated, no whitespace to match, in
either case), and — the dangerous one — a
coordinate wrapped across two `//` lines, where each line is its own comment
node so no single-node regex can bridge it. The Python side fixed wrapping
with `\s+` because a docstring is one node spanning every wrapped line; in
TypeScript it is a node *boundary*, and needs a different mechanism entirely.

None of the five is gated; each was handled by a check that ran once — a
hand sweep for the first, second and fourth, a throwaway line-pair detector
for the fifth, and nothing at all for the third until it was found. The
honest thing to record is what that bought: three rounds, each finding what
the last one missed. One wrapped site survived the sweep and was caught in
review. Seven more occurrences across five files survived that review — `Plan
C` in `coverage/renderer/spa_data.py`, `chaos plan 3` in `lifecycle.py`,
`task-12b-report.md` in two `topo/` files, and `task-14` twice plus `task-10`
in `covapp/pages/TicketsPage.tsx`. One survived even that: `pre-Task-11` in
`covapp/format.ts`, a file the first sweep had already stripped eight
coordinates from. It lasted because the fourth blind spot had been written
down as *lowercase* `task-12-report.md`, so a capitalized `Task-11` was never
in the search space — the write-up was narrower than the thing it described,
which is the same decay this page is about, one level up.

All five spellings scan clean today, verified by a scan that joins wrapped
comment runs and matches both cases; nothing fails if one comes back. That
gap between *clean* and *guarded* is this page's own distinction turned on
this page's own subject. A gate claiming total coverage would be the exact
failure warned about below, so this one states its blind spots instead.

## What binds each gate

A tool nobody runs is a tool nobody runs. This table is the binding: the
`make` target you would type, the `nox` session that wraps it, and the CI
job that enforces it on the pull request, and again on the push to `main` unless
[the pull request tested exactly the same](../contributing.md#what-main-runs-after-a-landing).

| Gate | `make` | `nox` | CI job |
| --- | --- | --- | --- |
| ruff (lint + format) | `lint-python` | `lint` | `lint-python` |
| tach + ast-grep | `lint-arch`, and pulled in by `lint-python` | `lint` | `lint-python` |
| lazy-export import rules (four parse-only tests: `test_patch_targets`, `test_no_import_time_lazy_exports`, `test_moved_name_spellings` and `test_internal_imports_skip_facades`, under `tests/unit/`; see {doc}`../contributing`) | `lint-arch`, and every pytest lane | via `tests_hostless_unit` (three tests) and `tests_hostless_guards` (`test_internal_imports_skip_facades`, `interpreter_agnostic`) | `tests-primary`, `tests-canary` and `tests` (the three); `tests-primary` alone (the fourth) |
| ty | `typecheck-python` | `typecheck` | `typecheck-python` |
| the lock matches `pyproject.toml` (`uv lock --check`) | `lock-check`, the first line of `check-python` | — | `lint-python` |
| every module under the test roots imports, nothing runs (`--doctest-modules` imports the helpers too) | `collect-check` | — | `lint-python` |
| the vocabulary guard (`test_vocabulary_guard.py`: the old project words are refused in every tracked file) | `check-vocabulary` (a working check), and every hostless unit run | via `tests_hostless_unit` | `tests-primary`, `tests-canary` and `tests` (the required `tests_hostless-3.10` decides a landing) |
| Biome + knip | `lint-ts` | — | `check-ts` |
| tsc | `typecheck-ts` | — | `check-ts` |
| vendored-source hash | `check-ts` | — | `check-ts` |
| vitest + unit coverage floor | `coverage-ts-unit` | — | `check-ts` |
| pytest (hostless matrix) | `coverage-hostless` (by hand, the whole selection in one run) | `tests_hostless_unit` (3.10–3.14), `tests_hostless_e2e` (3.10, 3.14), `tests_hostless_guards` (3.10) | `tests-primary` (the e2e and guards sessions and the unit session as two parts, `tests_hostless_unit_heavy` and `tests_hostless_unit_rest`, four jobs on 3.10, all but the guards instrumented), `tests-canary` (the unit and e2e sessions on 3.14, coverage off), `tests` (`tests_hostless_unit` on 3.11–3.13); the session shapes are in [the cross-Python matrix](testing.md#other-axes-typescript-doctests-cross-python) |
| the hostless coverage floor, judged on the fold of the primary's three data files | `coverage-hostless` — by hand; CI runs `make coverage-hostless-fold`, which enforces the same `CI_COVERAGE_THRESHOLD` and runs no test | none — the noxfile enforces no floor | `coverage-hostless` (needs `tests-primary`) |
| the changed-test repeat: a pull request reruns each test file it adds or modifies, under the selection of each lane that runs it ([the changed-test repeat](../contributing.md#the-changed-test-repeat)) | — | `tests_changed_repeat_unit` (3.10–3.14), `tests_changed_repeat_e2e` (3.10, 3.14), `tests_changed_repeat_guards` (3.10), `tests_changed_repeat_browser` (each engine) | `repeat-primary`, `repeat-canary` and `repeat-interior`, one job per hostless family beside the jobs of its lane (on 3.10 the unit family's one job repeats both unit parts), with its own 240-minute budget, on a pull request only ([#1252](https://github.com/ludachrish3/otto-sh/issues/1252)); the browser lane's is a step of `dashboard` — enforced by `tests/unit/test_changed_repeat_lanes.py` |
| the hostless certificates: the required contexts `tests_hostless-3.10` … `tests_hostless-3.14` | — | — | `hostless-primary` (needs `gate-admission`, `tests-primary`, `coverage-hostless` and `repeat-primary`), `hostless-canary` (needs `gate-admission`, `tests-canary` and `repeat-canary`) and `hostless-interior` (one context per interior Python; needs `gate-admission`, `tests` and `repeat-interior`, so a red on one interior Python reds all three): each runs under `if: always()` and fails unless every need succeeded, the repeat alone also passing as skipped (a push to `main` skips it), so a failed, cancelled or skipped producer, or a head `gate-admission` refused, turns the certificate red within seconds rather than leaving the required context pending |
| scoped per-commit run: `make quick PATHS="<paths>"` — the named paths, uninstrumented, parallel plus the `-n0` `serial_timing` twin; one empty leg is tolerated, two are red | `quick` | — | **not in CI** — the commit column only (`make gate-scope`), never a tip lane |
| the repository guards (the `interpreter_agnostic` family over `tests/unit`, uninstrumented) | `quick-guards` | — | **not in CI** — the commit column only (`make gate-scope`), never a tip lane; `make coverage` runs the same modules instrumented |
| scoped-gate oracle: the exact lanes a diff needs, this commit and the tip | `gate-scope` | — | **not in CI** — enforced by `tests/unit/scripts/test_gate_scope.py` (every tracked path has a row; the oracle census: every collected item of every test module is selected by a lane the oracle emits) |
| public-API golden: `tests/unit/api_snapshot/public_api.txt` is, byte for byte, the API dump of the tree (`scripts/api_snapshot.py`) | `check-api-snapshot` | via `tests_hostless_unit` | `tests-primary`, `tests-canary`, `tests` — enforced by `tests/unit/api_snapshot/test_public_api_snapshot.py` |
| public-API dump invariance: the dump regenerated on each supported Python, under its own `PYTHONHASHSEED`, from runtime dependencies alone, is byte-identical to the golden | — | `api_dump_invariance` | `api-dump-invariance` (3.10–3.14) |
| uv floor: otto's env code and the `otto env` e2e run against the declared minimum uv, binary and package both | — | `tests_uv_floor` | `uv-floor` |
| Jsonnet binding markers: a binary-only `uv pip compile` per target platform and supported Python says whether `pyproject.toml`'s markers install `gojsonnet` there, and the documented musl gap fails naming it (`scripts/check_jsonnet_markers.py`). It reaches PyPI, so it is no lane of the local gate; `tests/unit/test_jsonnet_markers.py` drives the same logic offline through a fake runner | `check-jsonnet-markers` | — | `lint-python` (the `jsonnet-markers` step) |
| dependency floors: the hostless unit suite with every runtime dependency pinned to the minimum `pyproject.toml` declares ([#1181](https://github.com/ludachrish3/otto-sh/issues/1181)); the per-push half is `make wheel-smoke`'s floor session | — | `tests_unit_floors` | `unit-floors` — a nightly lane: a floor drifts with a dependency bump, and the suite is the slowest hostless leg |
| breaking marks: each commit's golden is its own regenerated dump, and a commit that breaks the public API carries a `!` or a `BREAKING CHANGE:` footer (`scripts/check_breaking_marks.py`) | `check-breaking` (the one live goal of every tip; the hook runs it at the push) | — (it needs a commit range; see `noxfile.py`'s `lint`) | `lint-python` |
| conformance losses: no promise of the conformance suite is gone or weaker than at the merge base without a `Conformance-loss:` line in a commit message (`scripts/check_conformance_losses.py`) | `check-breaking` | — (it needs a commit range) | `lint-python` |
| docs teach only declared names, called in the shapes the API dump records, in code blocks and in prose spans (`scripts/api_teaching.py`) | `check-api-teaching` | — | `lint-python` |
| public callables take keywords only, except the positional parameters `api/public.toml`'s `[symbols]` table lists; a class is `@final` exactly when its subclass right is withdrawn (`scripts/check_api_keywords.py`) | `check-api-keywords` (inside `make lint-python`, so `make check-python` runs it) | `lint` | `lint-python` |
| test-isolation leak guard | `nox-unit-repeat` (by hand only; `make gate-scope` never names it) | `tests_unit_repeat` | `unit-repeat` — a nightly lane (since #795; it was CI's longest job by a factor of two), in four shards of whole files (`--unit-repeat-shard`, #1442): a leak shows up there, never in a local lane or a PR check |
| import budget | `profile` — gates each gated surface's file operations against its per-interpreter ceilings and target ratio, and prints the tracked surfaces (see {doc}`startup-performance`); never wall-clock, which fails for reasons outside the change | via `tests_hostless_unit` | `tests-primary`, `tests-canary`, `tests` — enforced by `tests/unit/import_budget/` |
| import-budget delta: the release tag nearest the merge base against the head, file operations per surface, unapproved growth fails, and so does a generated project the tag cannot run (see [the release process](../release_process.md#the-import-budget-delta)) | `budget-delta` (a `make release` stage) | — | `budget-scope` (does the diff reach the budget: `scripts/gate_scope.py --budget-eligible`; the base tag), `import-budget-delta (3.10)` and `(3.14)` (only when it does), `import-budget-delta (3.11)`…`(3.13)` (only when one of those fails, the approvals file changes, or on `main`), `import-budget` — the one required context, green when the legs the change needs passed |
| build-lane invariants: an `addopts` override keeps `-p no:tach`; every lane that excludes `serial_timing` re-appends it in a paired `-n0` leg (an exclusion without its leg makes the discriminators CI-invisible). **Not attempted:** the complement — that no lane running under xdist *selects* a `serial_timing` test — is not gated. The leg check can only audit lanes that *spell* an exclusion, and resource markers like `integration` and `browser` are applied by conftest hooks at collection, so no source scan can see them; asking pytest per lane (`--collect-only -m "<expr> and serial_timing"`) was run once as a hand audit when the marker was introduced, and never wired up as a standing check. The protection in force is the root conftest, which errors any `serial_timing` test that reaches an xdist worker. Make macros in a lane's `-m` are expanded first; an unexpanded one is reported, never handed to pytest | via `coverage*` | via `tests_hostless_guards` | `tests-primary` — enforced by `tests/unit/test_lane_invariants.py` |
| declared harness bounds: each lane must *declare* its runaway guard rather than inherit a library default (vitest `testTimeout`/`hookTimeout`, Playwright's `expect.set_options` ceiling, pytest's `timeout`), each at or above a floor drawn from measured contention. A runaway guard discriminates nothing, so the gate does not care what the number is — only that a human wrote it, since a library default never appears in a diff. The vitest configs are discovered, not listed. **Not attempted:** finding a wall-clock bound written *into* an assertion (`assert elapsed < 5.0`). No gate looks for those; they are found by review and by the `serial_timing` marker's runtime backstop below | via `coverage*` | via `tests_hostless_unit` | `tests-primary`, `tests-canary`, `tests` — enforced by `tests/unit/test_declared_harness_bounds.py` |
| probe-status honesty at the bed-probe helpers (`run_probe`/`probe_text`/`snapshot_host` raise on non-ok), plus AST scans banning the two consumer shapes found live: a factory unwrapping `.output` before the check can vet it (chaos lanes, where `run_probe` lives), and a `pkill`/`pgrep -f` pattern not built by `argv_pattern` — tree-wide over `tests/` since Wave 14, after the class regrew outside the lane scope (a self-killing cancel under a `suppress`, four `grep -v "$$"` probe mirrors). Stated blind spots: factories imported from other modules; patterns assembled outside literals/f-strings, including a pattern bound to a variable before the f-string (call `argv_pattern(...)` inline); exec-style list argv is out of scope (no wrapper shell to self-match). A third scan, over `tests/e2e` and `tests/integration`, refuses a bed test's lab-wide cleanup: its `otto run cleanup` argv carries `--no-reset-impairments --no-remove-tunnels` (`SHARED_BED_CLEANUP`) or is a dry run, because cleanup's impairment reset and tunnel reap take down what concurrent xdist groups placed ([#1735](https://github.com/ludachrish3/otto-sh/issues/1735)). Its stated blind spots: argv assembled from variables or one shell string and the in-process `otto.project.cleanup()` | via `coverage*` | via `tests_hostless_guards` | `tests-primary` — enforced by `tests/unit/test_bed_oracle_honesty.py` |
| ambient-env hermeticity: the runtime strip pin, a per-tree collection pin (conftest chains must not write `OTTO_*` at import — caught integration's year-old `OTTOPATH` re-injection), and a module-scope env-write AST ban over all conftests/fixtures (aliases and one-hop helper calls resolved; the root conftest's colour+strip block is the one sanctioned exception) | via `coverage*` | via `tests_hostless_guards` (`test_env_hermeticity`, `interpreter_agnostic`) and `tests_hostless_unit` (`test_conftest_env_writes`) | `tests-primary` (the first); `tests-primary`, `tests-canary` and `tests` (the second) — enforced by `tests/unit/test_env_hermeticity.py` + `tests/unit/test_conftest_env_writes.py` |
| private otto home: every test runs under a per-worker `OTTO_HOME` beneath pytest's basetemp (root conftest autouse), a test that unsets it to exercise the default pins `HOME` too, and the two out-of-process otto runners the tree owns (the e2e subprocess launcher, the docs capture script) set `OTTO_HOME` themselves — so nothing writes a workspace into, or walks, the developer's real `~/.otto` (8,974 leaked workspaces found there 2026-09-11, one per docs build) | via `coverage*` | via `tests_hostless_guards` | `tests-primary` — enforced by `tests/unit/test_otto_home_hermeticity.py` |
| skip policy: the chaos and embedded-coverage e2e lanes fail loud or pass, never skip (AST scan of both trees for `pytest.skip`/`importorskip`/`mark.skip`/`mark.skipif` — dotted with or without the `pytest.` prefix — plus the `from pytest import skip\|skipif\|importorskip` alias alley; the embedded-cov runner hard-fails on missing config or unbuilt artifact — the host-down rule extended to build/config absence). Stated blind spots, grepped zero at landing: `import pytest as pt`, `add_marker("skip")` strings, `unittest.SkipTest`, imperative `pytest.xfail`, out-of-tree parent conftests | via `coverage*` | via `tests_hostless_unit` | `tests-primary`, `tests-canary`, `tests` — enforced by `tests/unit/test_no_skip_lanes.py` |
| BusyBox artifact tier: real prebuilt BusyBox binaries, fetched into `~/.cache/otto/busybox` from the `ci-assets-busybox-1` release mirror with busybox.net behind it — or from busybox.net alone in nightly's `busybox-upstream-drift` job, under `OTTO_BUSYBOX_SOURCE=upstream`, which is monitoring rather than a gate: drift cannot change a pinned byte, so it opens an issue instead of reddening a push (it sat on CI's `busybox` job until a 2026-08-26 outage reddened main for an unrelated change) (trust-on-first-use hash pins — upstream publishes no signatures) and executed, measuring the applet contracts `src/otto/host/userland.py` probes for. Excluded from **every** default lane, because the fixture RAISES rather than skips when its source is down and a cold cache costs a ~5 MB download: a fetch failure must never red the ordinary gates. Since the mirror answers first, only losing **both** hosts can red this job now — busybox.net alone going down reds nothing on push. That exclusion is not maintained by memory — `tests/unit/test_tier_marker_invariants.py` pins the catch-all clause (G8), the opt-in lane's existence (G8b), its invocation from a blocking, `report-failure`-reporting CI job (G8c), what each `-m` expression can actually *reach* (G8d), the tier's presence in `testpaths` (G8e), lanes that select by **path** with no `-m` at all (G8f, added after `unit-repeat` was found fetching on every push), and the directory stamp plus the explicit per-test markers (G9, G9b) | `busybox` (`busybox-cache` primes the cache only) | — | `busybox` — enforced by `tests/unit/test_tier_marker_invariants.py` |
| air-gap + brand tokens + type drift | `web` | — | `dashboard`, `docs` (both run `make web`) |
| browser e2e | `dashboard` (Chromium; `dashboard-all` for all three) | `dashboard` (all three, serially) | `dashboard` (one parallel job per engine) |
| docs | `docs` | `docs` | `docs` |
| vendored-UI upstream drift | — | — | `untitledui-drift.yml` (its own workflow) |
| the lab bed on a runner (`coverage-bed-unix`, `conformance-bed-unix`, `stability-tunnel`, `conformance-bed-guests`, `coverage-bed-guests`, `coverage-bed-modules`, `stability-unix`, `stability-embedded`, `docs-captures-check`): the lanes `gate_scope.HOSTED_LANES` names are required through the `bed` check: `ci.yml`'s `bed-scope`, `bed-lanes` and `bed` run them through `bed.yml` and judge, and the local gate no longer requires them. The two conformance halves are then judged together by `conformance-results`, a third job of `bed.yml` | — | — | `bed.yml` (its own workflow; see `docs/contributing.md`, "The bed on GitHub" and "Hosted lanes") |
| Actions cache room: only `main` saves uv's cache, every `setup-uv` step restoring it elsewhere (pinned by `tests/unit/test_ci_uv_version.py`), and the caches a closed pull request's runs saved, or that no run has read for 7 days, are deleted daily (`scripts/prune_actions_caches.py`) | — | — | `actions-cache-prune.yml` (its own workflow) |
| Python coverage floor (96, lines + branches) | `coverage`, `validate`, `all` | — | **not in CI** — local only; `release` always runs `make coverage` itself, whatever an earlier run did |
| the bed half of the coverage selection (`(integration or embedded) and` `make coverage`'s markers), uninstrumented, pass/fail | `coverage-bed` | — | its three parts through `bed` (the lab bed on a runner, above) |
| The landing's gate: the oracle's tip lanes that are bed lanes and neither hosted nor suspended, stamped per lane on the committed tree; a tip with none needs no local gate | `gate-tip` (`make gate-scope` names the lanes) | — | the `local-gate` status on the head, required by `main`'s ruleset (posted by `make gate-tip`, or by `local-gate-stamp.yml` for a head that needs no local gate) and awaited by CI's `gate-admission`, which lets a plan that stamps no lane start CI at once; the pre-push hook refuses an unstamped tip on every branch push |
| the `local-gate` commit status: the head's tree, its merge base and the digest of its stamped lanes, posted once every stamped lane is green (`scripts/local_gate_status.py`), and for a head that needs no local gate by `local-gate-stamp.yml`, which runs `main`'s code once CI passed | `gate-status` (and `gate-tip` on green) | — | `gate-admission` + the ruleset |
| the maintainer's approval: a commit status, green at once on the maintainer's own pull request; on anyone else's pending until the maintainer's latest review approves the head, and red only on the maintainer's "Request changes" (`scripts/owner_approval.py`) | — | — | the `owner-approval` status (posted by `owner-approval.yml`, a `workflow_run` workflow, each time `owner-approval-trigger.yml` completes on a pull request event or review) + the ruleset; the release's CI verdict does not read it |
| the live merge rules of `main` against the committed ones (`tests/unit/test_landing_ruleset.py`, which reads GitHub's settings and runs only under `OTTO_RULESET_CHECK=1`) | `release-preflight` (the whole file) | — | `landing-rules` — a nightly lane with the workflow's read-only token; that token sees neither who may bypass the rules nor the merge buttons of the settings, so those two tests are deselected there and only the release reads them |
| chaos / stability lanes | `chaos`, `chaos-embedded`, `stability*`; `release-campaign` runs the stability tiers once inside `make release`, never the chaos lanes; `make gate-scope` names a single pass of a stability tier in the tip a link, tunnel or console change earns (hosted, so a pull request's `bed` check runs it), and for a stability test change ({ref}`the rule <gate-stability-lanes>`) | `chaos`, `chaos_embedded` | **not in `ci.yml`**, bar the single pass of each bed stability tier, a hosted lane — nightly runs the no-VM legs and, on GitHub's runners, the soaks, both chaos lanes and the console-release proof ([the nightly's bed lanes](../contributing.md#the-nightlys-bed-lanes)) |
| `otto_kmodcov` proofs: the fixture rebuilt per compiler and kernel column, the conformance suite and four version controls on each plain guest's gcc and clang cells, one round trip of the library on each debug base guest, and the module-vs-kernel-method comparison on each `-gcov` twin, judged against the committed {ref}`compatibility matrix <kmodcov-matrix>` ([what it proves](../developing/kmodcov-provisioning.md#what-make-kmodcov-proves)). `KMODCOV_GUEST_CELLS` and `KMODCOV_METHOD_GUESTS` select a subset; which image runs which tests is under [Plain and debug images](subsystems/kmodcov-guests.md#plain-and-debug-images); one full run with every published guest took 6136 s (1 h 42 min) on 2026-12-21 | `kmodcov`; `release-kmodcov-matrix` inside `make release` | — | **not in `ci.yml`**. Nightly runs the tests on the guests, one job for each kernel ([the old kernels' jobs](../contributing.md#the-old-kernels-jobs)); the rebuilds per compiler and kernel column and the matrix are for the dev VM and bed only |
| `otto_kmodcov` stability and chaos lanes: hundreds of loads per guest with exact counts, a clean kernel log and no lost memory, then dumps and unloads under races, storage faults and failed allocations ([what they prove](../developing/kmodcov-provisioning.md#what-make-kmodcov-nightly-proves)); `KMODCOV_GUESTS`, `KMODCOV_ROUNDS` and `KMODCOV_SCENARIOS` select a subset, and `KMODCOV_COMPILER` the compiler | `kmodcov-nightly`, on demand; `kmodcov-nightly-job` runs one kernel's share of a night, with limits made for GitHub | — | **not in `ci.yml`**. Nightly runs both lanes on every kernel with gcc and with clang 21 ([the old kernels' jobs](../contributing.md#the-old-kernels-jobs)) |

### What the release trusts CI for

`make release` does not re-run a leg that a required job of `main`'s green
CI run on the same tree already proved (the pending record reads that
verdict; `scripts/release_stages.py` is the one map, and `release_record.py
pending` prints one skip line per row):

| Release leg | Evidence |
|---|---|
| Makefile:check-python | lint-python, typecheck-python |
| Makefile:lint-arch | tests_hostless-3.10 |
| Makefile:docs@first | docs |
| noxfile.py:tests_hostless_unit@3.11 | tests_hostless-3.11 |
| noxfile.py:tests_hostless_unit@3.12 | tests_hostless-3.12 |
| noxfile.py:tests_hostless_unit@3.13 | tests_hostless-3.13 |
| noxfile.py:tests_all@3.14:hostless | tests_hostless-3.14 |
| Makefile:dashboard-all | dashboard-e2e (firefox), dashboard-e2e (webkit) |
| Makefile:check-ts | check-ts |

### The hostless wall clock

The hostless selection ran as three sessions side by side, so the hostless
long pole was the slowest session plus the fold, not their sum. (The primary's
unit session has since been split into two jobs, so that it stays well inside
its time limit; the rows below predate that.) The two
rows are the pull request's own measurements (the session shapes are in
[the cross-Python matrix](testing.md#other-axes-typescript-doctests-cross-python)):

| | hostless CI wall clock |
| --- | --- |
| before (run 41552061698) | 28.5 min |
| after (run 41596661346) | 19.8 min — the primary's unit leg (15.6 on an earlier run of the same pull request); its guards leg 11.5, its e2e leg 3.8; the canary's unit 7.6 and e2e 7.2; the interior interpreters 7.8–8.8; the fold 1.0 |

### The last two rows are the point

**`make coverage` is not in CI, and not in the landing either.** It is the
full pytest run at the 96 floor (a combined line+branch number, like every
Python floor here), plus the merged TypeScript floor, and no workflow runs
it. CI gates the *hostless* slice at 94.75 (`make coverage-hostless-fold`, the
`coverage-hostless` job), because the full run needs lab VMs. A contributor reading only
`.github/workflows/ci.yml` would conclude the 96 floor is enforced on push.
It is the release's: `make release` always runs it itself, and
also needs GitHub's run of the hosted bed lanes green on the same commit.

The landing runs the other half. **The bed lanes that are neither hosted on
GitHub nor suspended (the chaos lanes, below) run locally, and the `local-gate` status attests them.** `make gate-tip` runs the lanes the oracle
names for the tip (see
[Gating a branch before it lands](../contributing.md#gating-a-branch-before-it-lands)):
the diff's bed lanes that are neither hosted nor suspended (today only
`make kmodcov` can be, for a changed test marked `kmodcov`; `make docs-captures-check` and the three
parts of `make coverage-bed`, the bed half of `make coverage`'s selection, are hosted). The static lanes
(`make check-vocabulary`, `make check-python`, `make collect-check`) are not tip lanes: the required
checks `tests_hostless-3.10`, `lint-python` and `typecheck-python` run the same commands, and
the targets stay for working checks. A tip that names no such bed lane needs no local gate at all;
a change under `src/otto` alone names none.
It records each lane as a stamp under the
clone's common git dir, keyed by the committed tree (`HEAD^{tree}`), and posts
the `local-gate` commit status on the head, binding its tree, its merge base
and a digest of its lanes. `check-breaking` is the one live goal, never
stamped, because it depends on the pushed range: the pre-push hook runs it
over the landing range, and CI's `lint-python` over the pull request's. See
[the landing's gate is stamped](../contributing.md#the-landings-gate-is-stamped).
A head that needs no local gate (a pull request that is Dependabot's alone, meaning Dependabot's
and with nobody else's commit, or a plan that stamps no lane) gets the status from the `local-gate-stamp` workflow once CI passes (see
{ref}`Dependency updates <dependency-updates>`).

**CI admits the pull request on that status**: its first job,
`gate-admission`, lets CI start for every pull request Dependabot opened and for a head whose
plan stamps no lane, and refuses any other head whose `local-gate` status does not match. It runs the head's own code, so it decides only whether
CI starts: `main`'s ruleset requires the `local-gate` status and `gate-admission` (see
[Gating a branch before it lands](../contributing.md#gating-a-branch-before-it-lands)
for the attestation's trust model and the behind-`main` gap).

`make release` always runs `make coverage` itself, once its cheap stages
(the preflight, `main`'s CI verdict, the start of GitHub's bed run, the budget
delta) have passed: before any other test stage and before any stage that
commits. The release also starts a fresh GitHub run of every lane of
`gate_scope.HOSTED_LANES` on its own commit (`scripts/release_bed.py`) and
certifies only when that run is green too: the lab tests must pass on both
beds. What ties the release's run to a commit is the commit itself:
`release-preflight` refuses, before anything runs, a checkout that differs from
its commit (a modified or staged tracked file, or an ignored Python source
under a test root), a virtual environment on another Python than the primary
(3.10), and any variable on the `make` command line but `BUMP=` and
`NEW_VERSION=`, which are the release's own. The release's matrix,
`make nox-release`, then runs only the canary's bed half (`tests_bed`; the
non-primary hostless halves are main's CI, and
`test_the_canary_s_hostless_sessions_and_the_bed_leg_partition_tests_all` pins
that together they select what `tests_all` did). Outside the
release, the 96 floor is also reached through `make validate` / `make all`,
which invoke it via `COVERAGE_TARGET` (default `coverage-python`; `make ci`
overrides it to `coverage-hostless`). So the 96 floor is enforced by you
before you hand the work over, and the release will not take your word for
it.

The ceilings catch a surface that grew past its baseline plus 10 %; the
delta catches what the headroom let through. The `import-budget` CI job
fails a pull request, and `make budget-delta` stops `make release`, on any
surface that costs more file operations than it did at the previous tag
unless the committed approvals file approves it. The release measures every
Python, a pull request the oldest and the newest first — see
[the release process](../release_process.md#the-import-budget-delta).

**The chaos lanes and the stability soaks are not in CI either.** They are bed-hostile
by construction — they SIGKILL sessions, reboot hosts, and hold a lease on
the shared testbed — so they are excluded from every default gate and from
`ci.yml` entirely. Nightly runs the legs that need no lab: the
tier-2 real-signal chaos suite over a loopback sshd, a dockerized tier-3
slice, and `stability-unit` across the Python matrix. Nightly also runs the
hostless [probe-line cut sweep](../contributing.md#regression-test-categories).
The lanes that need a real host (`make chaos`, `make chaos-embedded`, the soaks of
`stability-unix`, `stability-tunnel` and `stability-embedded`, and the console-release proof)
run [nightly on GitHub](../contributing.md#the-nightlys-bed-lanes) too, on a lab bed of containers, and by hand on the dev VM. The gate oracle
never names a stability soak, only a single pass of a stability tier, and only
where {ref}`its stability rule <gate-stability-lanes>` says so. That single pass of
each bed stability tier is a hosted lane: CI's `bed` check runs it.
The stability tiers also run once in every release: `make release-campaign` (a stage of
`make release`) runs them at `COUNT=1`, then the console-release bed proof
(`make console-release-bed`, the `release_proof` marker), the dashboard replay soak,
hermetic conformance over every cell, and the BusyBox artifact tier. The
chaos lanes do **not**: by owner decision (2026-10-15) `chaos` and
`chaos-embedded` are not part of the release, because a red there is as
often a bed finding as a product defect (two runs on 2026-10-14 each
stranded a lab VM in its firmware after a warm reboot) and a release must
not wait on that. They run
[nightly on GitHub](../contributing.md#the-nightlys-bed-lanes) instead, so the lanes keep
producing signal. For the same reason they are not lanes of the local gate:
`SUSPENDED_LANES` in `scripts/gate_scope.py` ([the suspended-lane
rule](../contributing.md#the-landings-gate-is-stamped)) holds both back
without touching the oracle, since the nightly runs them. The release census
in `tests/unit/test_lane_invariants.py` proves that every test pytest
collects is selected by some stage of the release **or named in the owner's
exemption list** beside its reason (the chaos rows and the cut sweep's
nightly-only row are that list), so a lane
cannot quietly fall out of the release, and an exemption the release runs
anyway, or one that covers nothing, reddens too.

### The public-surface declaration

The declaration in spec 1 of
[#590](https://github.com/ludachrish3/otto-sh/issues/590)
(`docs/superpowers/specs/2026-10-04-public-api-manifest-design.md`) is live:

- `api/public.toml` declares the public namespaces, each with its tier, and
  otto's versioned formats. `scripts/api_manifest.py` reads it. A name is
  public if and only if it is in a declared namespace's `__all__`.
- `scripts/api_dump_child.py` imports the declared namespaces in a fresh
  interpreter and writes the **API dump**. Each binding gets one
  tab-separated record, and so does each ancestry (`mro`), call, constructor
  input, member, obligation, enum member and versioned format
  (`scripts/api_records.py` holds the grammar). The golden,
  `tests/unit/api_snapshot/public_api.txt`, is that dump, headed
  `# api-snapshot v2` then `# producer-schema <n>`.
- `scripts/api_compat.py` compares two dumps. A finding is a change an
  existing caller, subclass or reader can observe: a removed name, a
  narrowed call, a changed default, a new obligation, a dropped format
  version. Each needs a `!` or a `BREAKING CHANGE:` footer.
- `scripts/api_regen.py` regenerates any commit's dump from that commit
  alone: its archive, its lock, its manifest. `check-breaking` refuses a
  commit whose committed dump differs from its regeneration, marked or not.
- CI's `api-dump-invariance` job regenerates the dump on every supported
  Python (3.10–3.14), each under its own `PYTHONHASHSEED`, from runtime
  dependencies alone, and requires it byte-identical to the golden (nox
  `api_dump_invariance-<python>`).
- `scripts/api_teaching.py` checks every otto name the docs and the shipped
  examples teach, including taught use of an otto class's underscore
  members, and that every taught call, in a code block or an inline prose
  span, passes no more positional arguments than the dump's shape for that
  callable accepts. It gates in CI; run it locally with
  `make check-api-teaching`.
- `scripts/check_api_keywords.py` refuses a public callable that takes a
  positional parameter the manifest's `[symbols]` table does not list. It
  runs in `make lint-python` and CI's `lint` session; run it alone with
  `make check-api-keywords`.
- `scripts/api_agreement.py` proves each declared namespace's `__all__`
  against a fresh interpreter.
- The API reference follows the declaration: one page per declared
  namespace, and *Internals* for every other module.
  `scripts/check_docs_api_marks.py` checks the built site's stability marks
  and the manifest's per-symbol notes against it ({doc}`../api/stability`).

What a golden is, and how a commit is marked breaking, is in
[Branching and commits](../contributing.md#branching-and-commits).
The rules are in the dump spec
(`docs/superpowers/specs/2026-10-05-api-dump-design.md`).

## Why this page exists

This repository has run the experiment on itself, and the result is in the
2026-08-03 design review (§3/P5). Gated lines held for five weeks with zero
raises: the import-budget caps (whose snapshots *shrank*), the vendored-UI
content hash, the wire-type diff gate, the warnings-as-errors web build, the
air-gap and brand-token gates. Rules that existed only as prose decayed in
the very same window: "models never imports config" was violated as
literally worded, "open the DB before spawning the task" was replicated as a
comment at four call sites after a five-issue flake wave, and fifty-nine
dangling plan coordinates accumulated in shipped source. The difference was
never how well the rule was written; it was whether anything failed when the
rule was broken.

So this page has one editorial rule: **a gate belongs here; a convention
that is only written down does not.** If a row appears here, something
fails. If a rule matters and cannot appear here, that is a finding — either
build the gate, or write the rule where conventions live
({doc}`principles`) and accept that it will decay.
