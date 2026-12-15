# Products and dev tools in Jsonnet

*Design. Status: for the maintainer's approval. Builder check done 2026-12-14.*

## Intent

A project declares its products and dev tools as `[[products]]` and `[[dev_tools]]`
arrays in `.otto/settings.toml`. Real projects repeat themselves there:

- the same product is declared twice, once for a special slot and once for every
  other slot of the same board type;
- every product has a debug build, a virtual build (virtual labs) and a sealed build
  (real hardware only);
- each board carries its own software version.

TOML has no variables, loops, functions or includes, so each combination is written
out by hand. A matrix feature would cover only the board × version cross product,
not the special cases around it.

otto already depends on Jsonnet for lab templating. This design lets a project write
its products and dev tools as Jsonnet, which outputs the same entries the TOML arrays
hold today. Loops, functions and conditionals then state the pattern once, with the
special cases written beside it. The TOML arrays are deprecated and later removed.

## Goals

- A project can write `.otto/products.jsonnet` and `.otto/dev_tools.jsonnet`. Each
  evaluates to an ordered list of entries in exactly today's entry schema. Where no
  Jsonnet binding is installed, the same list can be written as plain
  `.otto/products.json` / `.otto/dev_tools.json`.
- Commands stay fast: rendered entries are cached on disk (see Decided).
- Every behavior of a declared entry is unchanged: `match`, `variant`, `kind` / `class`,
  kind parameters, "first match wins" among entries sharing a name, install order, the
  one-definition rule against providers, `artifact` anchoring, and every validation
  error.
- Every affordance reaches parity with the TOML path: `--list-products`,
  `--list-tools`, `otto -n run install` / `install-tools`, doctor, coverage reporting,
  and anything else that reads declared entries. Templating must never cost a user an
  affordance (maintainer ruling, 2026-11-18).
- The `[[products]]` and `[[dev_tools]]` TOML arrays are deprecated in 0.24: they still
  work, and they warn. They are removed in 0.26.
- A migration command converts a project's TOML arrays into the two Jsonnet files
  exactly. It is removed in 0.26 together with the TOML arrays.

## Non-goals

- Templating anything else in `settings.toml`.
- Per-host evaluation. The files do not see a host, a lab or the run; matching stays
  otto's (see Approaches).
- Changing the entry schema, the kinds or the provider seam. Python providers stay
  as they are, for rules a list cannot express.
- A TOML matrix or expansion feature.

## Anti-goals

- A product that is half in TOML and half in Jsonnet, or defined in two places that
  can disagree.
- Any loss of an affordance the TOML path has, or slower day-to-day commands. Commands
  that never read products, TAB completion first among them, must not render the files.
- Errors that point at rendered JSON instead of the line the user wrote.

## Approaches considered

1. **A Jsonnet file that outputs the entry list (chosen).** It is static: it evaluates
   without a host. otto validates its output with today's schema and matches it exactly
   as it does today. Order is preserved, so repeated names and install order behave as
   they do in TOML. It reuses the lab templating's renderer, import rules, error
   locations and per-operation render cache. Cost: a second language for people who
   only edit settings.
2. **Python providers (exist today).** They have full power, but they are code run per
   host rather than a reviewable list, and "the same name declared several times to fix
   order" does not map naturally onto them. They remain for rules a list cannot express.
3. **Jsonnet as a per-host function.** It is the most flexible option, but it renders
   once per host, which is slow on large fleets. It also restates `match`'s decision
   (which host gets what) in a second place.

A TOML matrix (`matrix = {...}` with `{placeholder}` expansion) was dropped: the real
cases are not a clean grid.

The maintainer picked approach 1, with separate files for products and dev tools. Keeping
them separate removes the need for a "product or tool" marker on every entry, and keeps
each file from sprawling.

## Decided

- **Files.** The defaults are `.otto/products.jsonnet` and `.otto/dev_tools.jsonnet`.
  Each list may instead be plain JSON, `.otto/products.json` / `.otto/dev_tools.json`,
  which Python's standard `json` module reads with no Jsonnet binding. This covers the
  platforms with no binding (docs/dependencies.md, "Known gaps"), and the TOML arrays'
  removal leaves no platform unable to declare products. Labs offer the same `json` /
  `jsonnet` pair. For each list, a project has at most one of the `.jsonnet` file,
  the `.json` file and the TOML array; two present is a load error naming both.
  The second matches the existing `[[dev_tools]]` key and `--list-tools`. `settings.toml`
  can name a different path for each, resolved against the project root like `artifact`.
  The setting's key name is the builder's call, but it must follow
  `settings.toml`'s existing conventions.
- **Output contract.** Each file evaluates to a JSON array of objects. Each object is one
  entry with exactly today's keys (`name`, `match`, `variant`, `kind` or `class`, and kind
  parameters). Order is meaningful and kept. Anything other than an array of objects is
  refused, naming the file. An empty array is a valid empty list.
- **One source per list.** For each of the two lists separately, a project uses either
  its TOML array or its Jsonnet file. If both are present, the project refuses to load
  with an error naming both. A project may therefore migrate products and dev tools one
  at a time.
- **One validation path.** The rendered objects go through the same parse,
  `to_runtime` anchoring (`base_dir` = project root, `owner`, `seam`) and validation as
  TOML entries, so every existing error applies unchanged. Where an error names an entry,
  it also names the Jsonnet file and the entry's index.
- **Renderer.** The lab templating's renderer (`otto.templating`) evaluates `.jsonnet`
  files, with its binding, its error mapping to file and line, `otto.libsonnet`, and its
  per-operation render memo. A `.jsonnet` file on a machine with no binding fails with
  the templating's existing "no binding" error, which also names the `.json` alternative.
- **Imports (maintainer-approved call; default root amended 2026-12-14).** A `.jsonnet`
  file imports from the project's `.otto/lib/` directory by default, as a lab source
  defaults to `lab_data/lib`. Its own directory is not an import root: `.otto/` also
  holds what otto writes (the coverage store, schemas), and walking it for freshness
  would cost every command file operations and invalidate the caches on every
  coverage capture. A settings key adds more directories, shaped like a lab
  source's `import_paths`, so a project can share a board or version table between its
  lab templates and its products. Those directories feed the freshness rule
  (`otto.templating.freshness.rendering_dependencies`).
- **When rendering happens (maintainer-approved).** The lists are read when the project
  loads, once per process, so a broken file fails the same way, at the same time, as a
  broken TOML entry does today: the project is skipped with a contained bootstrap error,
  other projects keep working, and the doctor's "a project the doctor passes is a
  project that loads" stays true. The startup scope check that reads the declared lists
  (`bootstrap.py`) is unchanged. TAB completion keeps its completion cache and reads the
  lists only when rebuilding that cache, within its existing deadline.
- **Render cache (maintainer ruling).** Rendered entries are cached on disk so commands
  don't pay a render each time. A 210-entry file renders in about 160 ms on the dev VM.
  - **Where:** under otto's cache home, beside the existing caches
    (`otto.config.home`), one record per project and list. `otto cache clear` and
    `otto cache prune` remove the records.
  - **Freshness:** a record is used only if every file the render may read is unchanged.
    That is the entry file, the import directories and `otto.libsonnet`, checked by
    stat through `rendering_dependencies`, never by rendering. The record also expires
    24 hours after it was written, whatever the files say.
  - **What is cached:** the rendered JSON array. Every read still parses, anchors and
    validates it exactly as above, so validation is never skipped and its errors stay
    current with the running otto. A record written by a different otto version is not
    used.
  - **Failures are not cached:** a render that fails or yields an invalid list writes no
    record, so the next command renders again and shows the error.
  - **Plain `.json` lists** are not cached: reading one costs a parse, which is cheaper
    than a cache check.
  - **Writes are atomic:** a temporary file then a rename, so two processes never read
    a half-written record.
- **Deprecation (0.24).** Loading a project whose `settings.toml` has a
  `[[products]]` or `[[dev_tools]]` key, even an empty one, emits a deprecation warning, once per process
  and per project. The warning names the array, the file to create, the migration
  command and the release that removes the arrays (0.26). It is a warning, not an error:
  the project loads exactly as before. It must not break machine-readable output; the
  builder places it where otto's other deprecations go.
- **Removal (0.26).** The TOML arrays are refused, with an error pointing at the
  Jsonnet files and the docs. The migration command is removed in the same release.
  Removal is a separate change in 0.26, tracked by its own issue.
- **Migration command.** It takes one project (the current one by default) and writes
  `.otto/products.jsonnet` and/or `.otto/dev_tools.jsonnet` from its TOML arrays.
  - **Exact output:** the same entries, in the same order and with the same values.
    It is a flat list, which users may then restructure.
  - **Removes the TOML arrays:** it removes them from `settings.toml` and keeps every
    other line, comment and formatting.
  - **Safe to run:** it refuses to overwrite an existing target file, and it supports a
    dry run that prints what it would write.
  - **Checked after writing:** it loads the project with the new files and checks that
    the rendered entries are identical to the old TOML entries. If they are not, it
    leaves `settings.toml` untouched.
  - **Output format:** it writes `.jsonnet` where a Jsonnet binding is installed and
    `.json` otherwise, and says which it wrote.
  - **Name and placement:** they are the builder's call, following otto's CLI
    conventions. Its help says it is removed in 0.26.
- **Docs.**
  - `docs/configuration/declared-products-tools.md` teaches the Jsonnet files first,
    with a worked example of the slot / debug / virtual / sealed / per-board-version
    case from Intent.
  - The TOML arrays get a deprecation note and a pointer to the migration command.
  - Every doc and example that shows `[[products]]` or `[[dev_tools]]` moves to Jsonnet.
  - The deprecation and removal schedule goes in the release notes.
- **Breaking-change marking.** 0.24 is not breaking: it adds a feature and deprecates
  another. 0.26 is breaking, because it removes the arrays and the command.

## Constraints

- **ONE DECISION, ONE PLACE (AGENTS.md).**
  - Rendering, error mapping, freshness and memoizing are the lab templating's; call them.
  - Entry validation and anchoring are `otto.config.project` / `otto.declared`'s; feed
    them.
  - Do not restate either.
  - The products and dev-tools paths share one function that differs only by seam.
- **Speed.** A command whose cache record is fresh must not import the Jsonnet binding
  or render. The import budget must not grow for commands that load no project.
- **Parity.** Every reader of `declared_products` / `declared_dev_tools` sees identical
  entries whichever source they came from. This includes host building, listing, the
  coverage reporter, bootstrap and doctor.
- **Tests.**
  - Both sources produce identical runtime entries for the same content. One test drives
    both through the same function with the same input.
  - Each refusal is tested: both sources present, a non-array output, an invalid entry
    reported with file and index, and a Jsonnet error reported with file and line.
  - The deprecation warning is tested.
  - The migration command round-trips the example projects and the test projects.
  - The cache is tested: a fresh record is used without rendering; changing the entry
    file or an imported file re-renders; a record older than 24 hours re-renders; a
    failed render writes no record; a record from another otto version is ignored; and
    `.json` lists read the same as `.jsonnet` ones.

## Left to the builder

- The `settings.toml` key names for the two path overrides, and the migration command's
  name and placement in the CLI.
- How each entry carries its source (TOML array or Jsonnet file plus index) through to
  error messages.
- Whether otto passes any external variables to the files. Default: none. A file that
  needs something can import it from `.otto/`.
- The import settings key's name, and the cache record's file layout and key, as long as
  the key covers the project, the list and the otto version.
