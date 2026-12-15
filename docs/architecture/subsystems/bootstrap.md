# Bootstrap and multi-project design

otto composes one running process out of potentially many projects. Each project
root named in `OTTOPATH` contributes independently — its own
`.otto/settings.toml`, its own `libs` joining `sys.path`, its own `init`
modules and test files. Bootstrap's two phases discover every project and import
its init modules; test files load only inside `otto test`'s pytest session
({doc}`../lifecycle` walks the shared path). Instructions, options classes
and host classes from every project land in the same flat registries,
indistinguishable to the CLI or to `all_hosts()`. See
{doc}`../../configuration/settings` for the settings a project contributes and
what happens at startup from a user's point of view. `otto init`
(`otto.init`, rendered by the
`otto.cli.init` leaf) works one project at a time: it gets a single project into
the shape bootstrap expects to compose.

## Areas, not a monolith

The command is organized around six **areas** — `settings`
(`.otto/settings.toml`), `schemas` (`.otto/schemas/`), `lab`
(`lab_data/lab.json`), `tests`, `instructions`, and the opt-in `kmodcov`.
Each has a detect and a scaffold function in `otto.init.areas` and a check in
`otto.init.doctor`:

- detect — does this area already exist here?
- validate — is what exists actually loadable? (the check)
- scaffold — write a minimal, working starting point.

Interactively it prompts per area; the flags are in {doc}`../../cli/init`.
An area that exists is validated, not overwritten; the write policy (otto-owned
files refreshed, user-owned files never edited) is in {doc}`../../cli/init`.
The run ends with a status table plus a "next steps" panel, exiting `1` if any
validation failed.

## The doctor is the ingest code

The architecturally important choice: validation reuses the **same boundary
models bootstrap uses** — settings validate through the settings spec model,
host entries through the same validator lab loading uses
({doc}`data-boundary`). `otto init` cannot drift from what otto actually
accepts, because there is no second validator to drift: the doctor calls
`compile_settings`, the loader's own compile, and resolves init modules with
`find_init_module`, which is not called by the loader but asks the same
`PathFinder` in the loader's search order. A project that passes `otto init`
loads, by construction.

The declared product and dev-tool list files
({doc}`../../configuration/declared-products-tools`) follow the same rule.
Discovery parses settings and never renders:
{func}`~otto.config.declared_lists.locate_list` decides where each list comes
from without reading a file. Right after discovery, bootstrap reads every
project's list files through
{meth}`~otto.config.project.Project.load_declared_files`, before dependency
resolution, so a project whose list fails is left out and its error, naming
the file, is contained as a broken settings file's is. A `.jsonnet` list
renders through the lab templating's guarded render
({mod}`otto.templating.guarded`), under one protection view over every
discovered project, built only when a `.jsonnet` list needs it; the rendered
text is cached on disk ({mod}`otto.config.declared_cache`). The doctor and
`otto init --migrate-declared` read the lists through the same
{func}`~otto.config.declared_lists.read_list`, at the root spelling bootstrap
uses ({func}`~otto.config.declared_lists.declared_scope`).

## Project activation

Composing every project into one process has a cost: before activation
({doc}`../../cli/projects`), every project named in `OTTOPATH` was equally
present in every invocation. A colleague's half-finished project with an
unimportable `init` module took down `otto host dut1 exec uptime` for
everybody, and the only cure was to edit the environment variable. Activation
makes "which projects is this run about?" a question otto answers per
invocation, from the labs the user already had to name, so a project that is not
part of the run cannot fail it by being broken. A project that declares no
`[project]` table stays always active, which keeps a single-project workspace
exactly as it was and makes activation opt-in for everyone else.

The reporting and enforcement rules each follow from what the user can
already see and what they asked for:

- **An unknown `-I`/`-E` name is a usage error**, not a no-op: the failure it
  prevents is a run the user believed was narrowed and was not.
- **Only `-E` gets a warning line in a fleet walk.** Every reason a lab
  verdict can leave a project out is already printed beside it, but nothing in
  that report records that the user typed `-E` at all.
- **The import-failure gate demotes on the lab axis only**, because it runs
  before the lab is built and its job is to protect lab construction from a
  half-registered world. A project forced active with `-I` stays fatal when
  broken: a run cannot be partly about a project that did not load.
- **Only build-up walks refuse over a dependency the labs dropped.** A
  cleanup that dies rather than removing what it can leaves the lab dirtier
  than it found it, and a report that dies whole is worse than a report with
  a row in it.
- **Help and completion offer only what the run's projects contribute**,
  decided before the lab loads, so a menu shows what can run under the
  selection rather than everything every project registered. A user can
  still find a hidden entry: typed in full, its `--help` prints and dispatch
  gives the refusal that names `-I`, and `-I <project>` lists it again
  ({ref}`project-scope-help`).

`[project] lab_patterns` has no default, and a table without it applies to no
lab: every-lab is spelled `[".*"]`, out loud, so match-all is a visible choice
and never a default that quietly widens a project's reach. Explicit targeting
(`otto host <id>`, `get_host("id")`) is bounded by the declaration too, so the
declaration is the one statement of what a run may touch
({ref}`project-scope`). A host reached as a hop needs only lab membership, so a
jump host the project does not own still carries its traffic. A scoping typo
cannot lock a user out: the recovery commands and the unscoped diagnostics
(`otto init`, `otto lab`) still run when nothing is in scope.

## The orchestration environment

One process means one interpreter, so the projects' glue code has to be
satisfiable from a single environment; `otto env` ({doc}`../../cli/env/index`)
builds it. Its choices:

- **otto installs itself the way it is running** — the same editable
  checkout, or the same wheel version. A pipx-global otto would otherwise
  import against the wrong site-packages, and the environment would be
  decoration.
- **The dependency preflight runs after the lab loads**, so it can ask the
  real activation question. A pre-lab approximation could not tell that a project
  whose `host_patterns` match no host is inactive, and would refuse the run
  instead of warning. It is metadata only — no network, no imports — which is
  what makes it affordable on every invocation.
- **otto runs the uv installed with it, never one from `PATH`.** uv is a
  runtime dependency, so `otto env` has one installer path and the uv it runs
  is a version otto's dependency range admits. The env records that uv's
  version beside otto's, as of the last create or sync. A uv found inside the
  env being replaced is refused before anything changes, since `create --force`
  would delete the executable it then runs.
- **The verbs otto's own messages name stay safe to follow.** `sync` never
  removes anything and builds a missing environment rather than refusing — a
  refusal would answer "your environment is out of date" with a second error —
  and `show` never fails on a broken environment, because a diagnostic that
  fails when things are broken is the one the user needed most.
- **Resolver failures are passed through, not guessed at.** otto adds a line
  naming the colliding projects only when it can attribute the failure; a guess
  would send the user to edit the wrong `pyproject.toml`.

## Where the code lives

- {mod}`otto.bootstrap` — the two-phase composition root: discovery (env +
  every project's `settings.toml`) and contained registration (each project's
  `libs` and `init` modules). Phase 1 is
  {func}`~otto.config.project.discover`, which reads settings and so lives in
  {mod}`otto.config.project`, below the root, and runs no user code; its
  {class}`~otto.config.project.DiscoveryResult` carries three fields — `env`,
  `projects`, and the `errors` for projects whose settings would not parse — which
  phase 2 folds into the {class}`~otto.bootstrap.BootstrapResult` alongside
  its own. {func}`~otto.bootstrap.invalidate` drops every cached result and
  is the supported recovery path for a long-lived embedder: fix the project or
  the environment, invalidate, bootstrap again. That is also why the errors
  ride the cached result rather than a parallel module global — recomputing
  discovery necessarily recomputes them, so a stale error cannot outlive the
  discovery that produced it. The four project accessors —
  {func}`~otto.bootstrap.get_projects`, {func}`~otto.bootstrap.get_ordered_projects`,
  {func}`~otto.bootstrap.get_env` and {func}`~otto.bootstrap.is_bootstrapped` —
  are imported from here, their public path; `get_env` is discovery's, defined
  in {mod}`otto.config.project` and re-exported here lazily, so importing the root
  loads no project loader, and the other three are defined in
  {mod}`otto.declared`, beside the composed state they read, and re-exported
  here. {func}`~otto.bootstrap.get_projects` and
  {func}`~otto.bootstrap.get_ordered_projects` bootstrap on first use and
  {func}`~otto.bootstrap.get_env` runs discovery only;
  {func}`~otto.bootstrap.is_bootstrapped` never forces either; none runs at
  import. {func}`~otto.bootstrap.get_completion_names`, the CLI's
  completion-cache snapshot, is defined in {mod}`otto.registry` and
  re-exported here. Every command resolution loads that module anyway, and
  the CLI reads the snapshot there, so resolving
  a command for `--help` or a TAB loads no composition root, and
  {func}`~otto.bootstrap.invalidate` clears it. The error types the root
  re-exports, {class}`~otto.config.scope.BootstrapError` and its kin, are
  defined in {mod}`otto.config.scope`, below every layer that raises or
  catches them
- {mod}`otto.declared` — the declared products and dev tools core; it also
  holds the composed state, which the layers below the root read instead of
  importing it: the published results, the initiator, and the readers over
  them, {func}`~otto.declared.compose` (the one read that starts a
  composition) and {func}`~otto.declared.current_projects`, the projects taking part in
  the run where no context is in hand. {func}`~otto.bootstrap.bootstrap` publishes the
  in-progress result before the projects' init modules run, then the complete
  one; a failed composition and {func}`~otto.bootstrap.invalidate` withdraw
  both. Importing {mod}`otto.bootstrap` installs the catalog's initiator, and
  installing runs nothing. {func}`~otto.declared.declared_for_host` reads only
  what was published and never composes. {func}`~otto.declared.scope_for_project`
  reads the complete result, else the in-progress one, else asks the
  initiator to compose; in a process
  that never imported the root there is no initiator, and it admits (answers
  `None`), as it does when composition fails. The CLI and every public entry
  point that can compose import the root first, so they behave as before:
  {mod}`otto.context`'s resolver loads it before it returns
  {class}`~otto.context.OttoContext` or {func}`~otto.context.open_context`
  (the run context itself, `otto.run_context`, sits below the root and
  composes through the initiator), while {func}`~otto.suite.run.run_tests`,
  {func}`~otto.suite.prepare_run`, the coverage entry points,
  {func}`~otto.session.install_logging` and the `otto.testing` host checks
  load it on the call that reads the projects
- `otto.init` — the `otto init` doctor and scaffolder over the areas
  (settings, schemas, lab, tests, instructions, kmodcov): detect / validate /
  scaffold, reusing bootstrap's own ingestion code; `otto.cli.init` only
  renders it

**A process that never imports the root composes nothing.** Take a library
process that registers a product or dev-tool provider through the public
{func}`otto.registry.registering_project` and never imports {mod}`otto.bootstrap`.
The provider gate judges each host built stamped with its lab: a lab load
({func}`otto.lab.load_lab`, `otto.load_lab`, a
{class}`~otto.labs.LabRepository`'s loader such as the built-in JSON
repository's), a direct {func}`~otto.host.create_host_from_dict` call with a
`lab_name`, and the container hosts {mod}`otto.docker.compose` stamps from
their parent. With no initiator, {func}`~otto.declared.scope_for_project` admits,
so that provider runs on every such host. And because nothing composes, the
projects' init modules do not run in that process, so their
declared products and dev tools and the providers they register attach
to no host either. To keep the narrowing and the declared entries, import
{mod}`otto.bootstrap` first, or start from an entry point that composes (the
`otto` CLI, {func}`otto.open_context`).
