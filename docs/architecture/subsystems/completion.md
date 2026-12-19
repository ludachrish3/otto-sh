# Shell completion and the shim

A warm `otto <TAB>` has to run bootstrap and load Typer (which vendors
click) and rich before it can print a single candidate — none of which the
answer itself needs. `otto._shim` is a second, much smaller entry point
that answers a bash TAB straight from the completion sub-caches, standard
library only, from the records its words need, whatever their age, and
without a stat of anything they were built from. Anything it cannot answer
that way runs the full CLI in the same process; see
{doc}`Shell completion <../../cli/shell-completion>` and
{doc}`the cache page <../../cli/cache/index>` for the user-facing
behavior this subsystem serves.

## Two paths, one answer

The shim is a second implementation of Typer's own bash completion, so it must
match byte for byte, not "close enough". The contract is enforced by generating
a corpus of command lines against the bootstrapped app (the real dispatch tree,
not a warm-load stub) and asserting the shim's answer equals Typer's for every
case it accepts, in `tests/unit/shim/test_differential.py`. The corpus is
generated from the serialised tree itself — every command, every option, every
fragment and complete-word shape, under four `OTTO_LAB` environments — and
compared in eight interleaved slices (one parametrized test each, so xdist
spreads what was a single 4-minute test across workers; every slice walks
every command group). The tests assert three things. Zero mismatches over
every case the shim answers. A floor of `MIN_ANSWERED_PER_CHUNK` answered
cases per slice, so a change that collapses coverage into hand-overs fails
loud rather than passing quietly. And a counted histogram of
the hand-over reasons: each must fall in a named class (a `live` completer, a
`tunnel add --hosts` fragment past its first comma, a value attached to a flag
that takes none, stacked short flags), and the two
"unknown option"/"unknown command" classes are counted EXACTLY against the
hand-written lines that produce them. That last one is load-bearing: a generated
shape that Typer never reaches hands over on both sides and looks like coverage
otherwise — an earlier version of the generator walked host verbs with no host
id, and most of its hand-overs were that artefact rather than any rule of the
shim's. Every function in the shim that mirrors Typer or click names what it
mirrors, so a change to one side is a deliberate change to both.

## The entry

The shim reads the completion cache's sub-caches: one record file each,
under `<workspace>/completion/v<schema>-<hash>/`, this otto installation's
directory. Which records a TAB opens, how it serves a stale one, and how long
it waits for a missing one are on {doc}`completion-cache`, "The TAB path";
the shim does that through `otto.subcache.NamesView` and
`otto.subcache.answer_with_builds`, the same reader the Typer path uses.

At a test-name or `-m` site the shim answers from those projects' tables,
with the names and markers pytest last recorded. It checks that each table
is this venv's (its interpreter, venv, installation and settings), but stats
nothing the table tracks, its pytest config files included; the check of
those runs in the refresher, at most once per ten-minute window
({doc}`completion-cache`, "The test-names cache").

A hand-over is never about the cache's freshness: the shim hands over only a
TAB it does not model ("The resolver", below) or every TAB with the cache
off. The Typer path that answers a handed-over TAB is given the view the shim
read, so it reads no record twice.

## The tree

The tree is the bootstrapped command graph, serialised by the refresher's
build and stored in two records: otto's own tree in `builtin`, and what the
projects and plugins add to it in `registered` (`grafts`, `node_candidates`),
composed again at answer time.
A `Node` is `{name, params, commands, group}`; `group` is the *parser's*
shape, not "has subcommands" — it records whether the underlying class is a
`TyperGroup` or a leaf `TyperCommand`, which is what actually decides how
click parses interspersed options and positionals. A `Param` carries its
flags, whether it takes a value, `multiple`, `nargs`, its list-segment
separator, and a `Source` describing how to answer it (`static`, `payload`,
`tests`, `markers`, `observed`, `echo`, `none`, or `live`). `otto test`'s `NAMES` is a
variadic positional with a `tests` source and no separator, so each word
completes one test name. Host verbs get their own
layer: the `host_views` record holds a map from each host class name to
that class's verb nodes, since a verb shared across classes can have a
different signature per class; the resolver opens it, and picks the right
map, once it knows the typed host id's class. A `payload` source may also be
`host_scoped`: the resolver keeps the typed host id and the host group's
`--term`, and the source reads that host's bucket of `logins_by_host`
(`--user` on the host verbs), filtered by the source's `flavour` and the
term. The filter is written once, in `otto.cli.completers.filter_logins`,
and mirrored in the shim.

Every completer in the CLI declares its `Source` with the
`completion_source` decorator (`otto.cli.completers`); the tree serialiser
just reads that declaration off the completer function. A completer with no
declaration is serialised `live` — always a hand-over — and a unit pin
enumerates every completer in the CLI and fails by name if one lacks a
declaration, so a newly added completer cannot silently regress its TAB into
the slow path.

## The resolver

`otto._shim_complete.resolve` walks the argument words before the fragment
against the tree, mirroring click's own two-parser split: a `TyperGroup`
stops consuming options at the first non-option word
(`allow_interspersed_args = False`) and hands the rest to subcommand
resolution, while a leaf command interleaves options and positionals freely.
The walk understands the option forms click accepts exactly (`--long`,
`--long=value`, `-svalue`), `--`, a pending value-taking option, positional
consumption and subcommand descent; a stacked short-flag group and any long
option that is not an exact match hand over rather than guess. Anything else
the walk does not model also raises `Handover` — an unknown option, an
unknown subcommand, a `live` source, an option taking more than one word,
and a value attached to a flag that takes none (`--debug=x`), which click
answers by raising `BadOptionUsage` and abandoning the parse of that whole
command — and the caller falls back to `otto.cli.main.entry()`, which is
always right.

## The run's projects

A TAB offers only what the run's projects contribute
({ref}`project-scope-help` is the rule), and the shim decides that from the
cached scope metadata (`project_scopes` and the owner maps;
{doc}`completion-cache`, "What each payload key holds")
without loading a lab. Every decision in it (splitting `-I`/`-E`, normalising
names, the pre-lab verdict over `lab_patterns`, the required closure, and
admission by kind) is made in one place, `otto.pre_lab_scope`, a standard-library
leaf that imports only `re` and `typing` and no otto module. The full CLI
calls the same leaf through `otto.cli.invoke.offered_scope`.

Once per TAB, `_offer_scope` reads the cached `project_scopes` and the root's
`-l` (or `OTTO_LAB`), `-I` and `-E` words, which the resolver carries through
every descent as it carries `root_lab_values`, and returns the leaf's
`OfferScope`, or `None` when nothing can be dropped. Then:

- a menu (`_offered_commands`, mirroring `otto.cli.invoke.offered_names`)
  keeps a child whose node records no `admission`, or whose `owners` the
  leaf's `admitted` admits by that kind;
- an owned payload's values (`_offered_values`, mirroring
  `otto.cli.completers.offered_values`) keep a value with no owner in
  `owners[key]`, or with one the run keeps;
- a test-name or `-m` site (`_kept_roots`, mirroring
  `otto.cli.completers.offered_roots`) reads only the kept projects' tables,
  so a dropped project's missing table is never waited for, and with no
  kept project no table is read and no check of them is asked for;
- under a node recorded `"scoped": false`, none of the three filters
  (`_filtering`, mirroring `otto.cli.invoke.scoping_applies`).

The shim imports the leaf lazily, never at module level. When nothing can be
dropped (`_can_drop`, the named mirror of the leaf's `can_drop`: no `-E`
word, and no lab selected while some project has a `[project]` table), the
leaf is never imported, so such a TAB costs the file operations it cost
before TAB followed the run's projects. A TAB that can drop a project, an
`-E` or a lab selected in a workspace that declares a scope, imports it: one
more module.
`tests/unit/test_shim.py` pins the leaf as the shim's only deferred
first-party import but one, `otto.subcache_refresh` (with `subprocess`), which
only a TAB that builds a missing record imports. Scope metadata the
payload checks refuse reads as absent, and its record is rebuilt.

Two small decisions the shim needs whatever the scope live in the
completion leaf it always loads (`otto.subcache`), not in the scope leaf:

- `_NORMALIZE_RE`, the slug normalisation of `workspace_key`, a mirror of
  `otto.pre_lab_scope.normalize`; `tests/unit/shim/test_resolver.py` pins
  the whole key against `otto.config.home.workspace_key`.
- `valid_str_list`, the element-by-element check of the lists a `-l` or `-m`
  TAB reads whatever the projects declare (`offered_labs`, `labs`,
  `builtin_markers`): one of the payload checks every reader asks
  (`otto.subcache.PAYLOAD_CHECKS`). Which lab list `-l` reads is the scope
  leaf's `lab_universe_offered`, asked only when an `-I` word is on the line.

## The window

There is no window over a stat pass any more: a TAB stats nothing a record
tracks. Each record has a check window instead (60 seconds; ten minutes for
a test table), and the first TAB after it lapses queues the refresher's
check of that record's inputs. A change to a tracked file therefore reaches
TAB about a minute, plus one TAB, plus the rebuild, after it is made. The
rules, and what the cache can miss and for how long, are on
{doc}`completion-cache` ("The check window", "What it can miss, and for how
long").

**Known inequalities**, beyond the window itself:

- `otto test --list-markers <TAB>` — on the *full* path, the eager,
  value-only `list_markers_callback` (`otto.cli.test`) renders its Rich
  panels straight into the completion stream, because that callback has no
  way to see that parsing is resilient. This is a pre-existing bug in the
  full path, being fixed separately; the shim never calls the callback, so
  it answers this site cleanly.
- Typer's vendored click's `get_help_option_names` returns
  `list(set(...))`, so the *order* of `-h`/`--help` candidates is
  per-process (hash-seed dependent). The cached tree freezes the order from
  whichever process wrote it, so the
  shim's order can differ from a given full-path process's — the *set* is
  always identical.

## What a TAB costs, and how it is measured

A TAB's file-operation cost is decided by the path that answers it, not by
the kind of its parameter. There are two families of path:

- **The shim answers** from the sub-cache records its words need, read
  whatever their age and without a stat of anything they track; what the source kind
  does after that (`payload`, `static`, `none`, `observed`, `tests`,
  `markers`) is in-memory work over the records already read.
- **The full CLI answers** after a hand-over. Its cost is whatever the
  completer does once it runs.

The import budget (`scripts/import_budget.py`; what it counts and how its
ceilings work is on {doc}`../startup-performance`) measures each kind of TAB
in each state its sub-caches can be in (`TAB_KINDS`, `Surface.subcache_state`):

- **window** (`completion_<kind>_warm`): every record the TAB reads is inside
  its check window, so it opens them and starts nothing;
- **due** (`completion_project_due`): `registered` is past its window, so the
  TAB answers, then queues it for the refresher; the refresher's own count is
  printed as `tracked_refresher_due`;
- **missing** (`completion_<kind>_cold`): a fresh home, so the TAB has the
  refresher build what it reads and waits for it (with the build's deadline
  lifted, so the answer is the built one); the refresher's count is printed
  beside the TAB's.

The TAB's own counts are gated in every Python minor's ceilings file,
the bytes it reads from the cache (`cache_read_bytes`) among them. `unix+templated` is two labs [combined with
`+`](../../cli/selecting-a-lab.md#combining-labs-with-): the generated project's json `unix`
lab and the `templated` lab its jsonnet source renders, so one answer holds a host
from each.

| Surface | The TAB | What it measures |
|---|---|---|
| `completion_project_warm` | `otto <TAB>` | the shim's command menu from `builtin` and `registered` |
| `completion_labs_warm` | `otto -l <TAB>` | the lab names, from `labs_hosts` |
| `completion_host_warm` | `otto -l unix+templated host <TAB>` | a `payload` site the shim answers, with a host the jsonnet lab source renders |
| `completion_host_verbs_warm` | `otto host test1 <TAB>` | a host's verbs, from its class's view in `host_views` |
| `completion_instructions_warm` | `otto run <TAB>` | the project's instructions, from `registered` |
| `completion_options_warm` | `otto test --<TAB>` | a verb's options, from the command tree |
| `completion_instruction_options_warm` | `otto run with-option --<TAB>` | an instruction's own option, from `registered` |
| `completion_test_warm` | `otto test T<TAB>` | a test-name site the shim answers from the project's test table, starting no refresher |
| `completion_docker_observed_warm` | `otto docker logs --parent test1 <TAB>` | an `observed` site the shim answers from the `docker_observed` record |
| `completion_project_due` | `otto <TAB>` | the same menu with `registered` past its window: the answer, then the queue |
| `completion_<kind>_cold` | each window TAB but `docker_observed`'s, on a fresh home | the bounded build: the TAB that started the refresher and waited for it |
| `completion_project_handover` | `otto tunnel remove <TAB>` | a `live` site: the hand-over and the completer behind it |
| `completion_hosts_past_sep_handover` | `otto tunnel add --hosts` past its first comma (the measured TAB types `test1,`) | a list past its separator: the hand-over, host discovery and the narrowing to test1's segment |
| `completion_remote_path_hit` | `otto host budget-ssh get <TAB>` | a remote path whose listing is cached: bootstrap, the reservation gate (no `[reservations]`), the lab and the cached listing |
| `completion_remote_path_hit_reserved` | the same TAB | the same hit with `[reservations]` declared and the reservation answer cached: a second lab load and one sidecar read, and no backend built |

**A count is kept only from the path it names.** Each surface's measured
run must prove which path answered and what it answered, or its count
neither gates nor is recorded. A shim surface proves that the full CLI never
loaded (`SHIM_DENY`); a window surface also that the TAB started no refresher
(`WINDOW_DENY`: neither `otto.subcache_refresh` nor `subprocess` loaded), a
due one that it did, and a cold one that the refresher ran (its
`refresher.json` written by the run). A hand-over surface proves that its
completer's module loaded. Every TAB surface but `completion_project_handover`
checks its answer, and every warm one checks that no sub-cache record or
publication lock (and no remote-path sidecar) changed across the run, so a
TAB that built or refreshed a record cannot pass as the warm path. Each check
is a `Surface` field in the script (`expect_not_loaded`, `expect_loaded`,
`expect_answer`, `expect_answer_exact`, `window_leg`, `cache_unchanged`,
`subcache_state`).
`completion_host_warm`'s rendered host (`expect_answer_templated`) is asked
only of an interpreter that loads a jsonnet binding; on one with none (CPython
3.15 on aarch64 today) the result notes the dropped line in `proofs_skipped`,
and the count is gated all the same.

**Kinds that share a measured path.** A `static`, `none` or `markers` site
costs what its profile's representative costs, so it has no surface of its
own: `tests/unit/shim/test_subvariant_cost.py` records one whole TAB per
kind in a fresh child, through the one recorder
(`tests/_fixtures/recorded_tab.py`), and asserts that its file operations
equal the representative's. That recorder counts `os.stat` only; an
`os.lstat` or a `pathlib` stat added to one of those kinds' paths is counted
only by the measured representatives, under strace.

**Unmeasured on purpose.**

- **The remote-path listing miss.** It is the one TAB that contacts a host,
  and its cost depends on that host and its hops.
- **A reservation-cache miss** at a remote-path site. Its cost is the
  reservation backend's.

**One limitation, declared.** The remote-path hits read a listing their
writer stamped with the real clock, and the TAB trusts a listing for
`LISTING_TTL_SECONDS` (`otto.config.remote_completion_cache`, 45 s). A machine
loaded enough to take longer than that between the writer and the end of the
measured run measures a miss. The miss fails closed: the proofs catch the
live listing, so no count is kept. The verdict then adds that the seeded
listing expired, with the seconds that passed, so the failure reads as
overload, not a regression. Measured runs take about a second, more than 25
times inside the TTL.

### Adding a completion site

`tests/unit/import_budget/test_completion_coverage.py` enumerates every
value-taking parameter of the serialised tree, through every host class's
view (`tests/_fixtures/completion_sites.py`), and fails, naming the site,
when no gated surface measures it. Two maps next to `SURFACES` decide which
surface that is:

- `SITE_PROFILES` maps a site the shim answers by its source kind. A new site
  of an existing kind needs nothing. A new kind needs an entry, and a
  surface of its own if no existing validation reads its data. `echo` has no
  site today, so it has no entry; its first site fails the test until it is
  mapped.
- `HANDOVER_SITES` maps each site the shim hands over by its identity
  (command path, host class, parameter), one entry per host class. A site
  hands over when its source is `live`, when it is a list that goes `live`
  past its separator, or when it takes more than one word. A new one needs
  an entry, pointing at the surface whose path it shares, or at a new
  surface when none does.

The test also fails on a listed site that no longer exists or no longer
hands over. `VARIANT_SURFACES` names the measured completion surfaces no site
maps to (the menus, the due and cold states, `completion_remote_path_hit_reserved`),
so a surface that nothing reaches fails too. Adding a surface is in
[Contributing](../../contributing.md#the-import-budget).

### Decided twice

The shim answers from each completer's declaration with its own standard-library
code, so some decisions are made once in the completers and again in the
shim. Where both sides answer the same site, the differential test (above)
compares them. The list records where they are; nothing in it is scheduled
to change, and a change to one side is a change to both:

- **Completer bodies and the shim's interpreter of the same declaration:**
  - `otto.cli.completers.filter_logins` and `_host_logins`;
  - `otto.cli.completers.selected_lab_names` and `selected_labs`;
  - `otto.cli.completers.lab_scoped_host_ids` and `_lab_host_set`;
  - `otto.cli.docker._default_parent_for_tab` and `_default_parent`;
  - `otto.cli.docker._image_ref_completer` and `_observed_values`;
  - `otto.config.completion_cache._fresh_lists` and `_fresh_sub_entry`;
  - `otto.cli.main._log_level_completer` and `_static_values`;
  - `otto.link.derive.link_attaches` and `_link_attaches`.
- **Two sources for the links site:** the shim answers `otto link` from the
  cached `links` key, and `otto.cli.link._link_completer` recomputes the
  links from the projects, ignoring that key.
- **The past-the-comma hand-over:** the shim hands over because the `hosts`
  source is `live_past_sep`, and `otto.cli.tunnel._hosts_completer` checks
  for the comma again to decide whether to narrow.
- **Separated-list completion:** `otto.utils.complete_separated_list` and the
  shim's copy of it.
- **Caches the shim never reads:** the remote-path and `tunnel remove` sites
  each keep one.
- **Walks of the context chain:** `selected_lab_names` and
  `host_group_request` in `otto.cli.completers`, and `_collect_chain_params`
  in `otto.cli.remote_completion`, each walk the parent contexts for the
  parameters they need. The shim's `Resolution` carries the same values
  (`root_lab_values`, `root_include`, `root_exclude`, `host_id`, `term`)
  from its own parse of `COMP_WORDS`.
- **Host-class verbs:** the serialised per-class views the shim reads, and
  `HostGroup.scoped_names` (`otto.cli.expose`), which the full CLI calls.
- **The run's projects:** only the plumbing ("The run's projects", above):
  `otto.cli.invoke.offered_scope` and `_offer_scope`,
  `otto.cli.invoke.offered_names` and `_offered_commands`,
  `otto.cli.completers.offered_values` and `_offered_values`,
  `otto.cli.completers.offered_roots` and `_kept_roots`, and the reading of
  the selection itself: `otto.cli.invoke.scope_selection` (through
  `selection_from_params`, over the values `otto.cli.main.parse_lab_selection`
  and `parse_project_list` split) and the shim's `selected_labs` with
  `Resolution.root_include` / `root_exclude`. The decisions are the leaf's, called from both sides,
  except the two named mirrors above.
  `test_the_scoped_shim_equals_typer_over_every_selection` in the
  differential test compares the two sides over a scoped workspace.

The names without a module are in `otto._shim_complete`.

## Where the code lives

- `otto._shim` — console-script entry point; decides `--version`, a bash
  TAB, or a hand-off to `otto.cli.main.entry`, and queues what the answer
  found due once it is written.
- `otto._shim_complete` — the resolver: locate the workspace, parse
  `COMP_WORDS`, read the records the words need, answer. Standard library
  only.
- `otto.subcache` — the sub-cache reader the shim and the Typer path share
  (`NamesView`, `answer_with_builds`, `compose_tree`, `PAYLOAD_CHECKS`).
  Standard library only.
- `otto.subcache_refresh` — the refresher lock, requests and spawn, imported
  only by a TAB that queues or builds a record.
- `otto.config.completion_tree` — the tree serialiser (`serialize_tree`,
  `split_tree`); the refresher's build only.
- `tests/unit/shim/test_differential.py` — the equality proof.
- `scripts/import_budget.py` — the TAB surfaces and the site map
  ("What a TAB costs, and how it is measured", above).
