# User-level lab sources: one lab repository serves many projects

Issue: #1495. Status: approved by the maintainer, 2026-11-30. Reviewed in two rounds by Astra and Fable; what they settled is folded in, and what they could not settle was ruled (§11).

## 1. Intent

Lab data and project logic are coupled. A lab source is declared in a project's committed `settings.toml`, and its relative paths anchor to that project's root. Lab data shared by several projects must be copied into each project or named by an absolute path, which only works if every user keeps it in the same place.

The preferred model is a **separate lab repository**, cloned by each user wherever they like and used by every project. Each user declares their lab sources once, by name. A project names the user sources it needs and knows nothing about where they are, which backend reads them or how they are laid out.

## 2. Goals, non-goals, anti-goals

Goals (each a maintainer ruling)

- The user file declares several named lab sources.
- A project names the user sources it expects and loads only those. A user's other sources cost it nothing, so several small lab repositories work as well as one.
- A project naming a source the user has not declared is refused with a message that gives the entry to add.
- The docs make the user-level source the primary way to set up the JSON backend. A project-declared source is for lab data tightly coupled to the project and the product under test.
- `otto init` can scaffold the reference and write the user entry.
- Additive: no existing settings file changes meaning.

Non-goals

- A user source that applies to projects that did not name it.
- Fetching or cloning a lab repository.
- A project overriding a user source's options at the reference.
- Reading a shared lab file once when several projects reference it (§5 keeps one instance per project).

Anti-goals

- A reference that silently reads nothing: source not declared, clone missing, wrong branch.
- A project whose lab view depends on a user source it did not name.

## 3. Shape

User file (`~/.otto/settings.toml`):

```toml
[[lab.sources]]
name = "site-labs"
backend = "json"
paths = ["~/src/acme-labs/labs"]

[[lab.sources]]
name = "rf-team-labs"
backend = "json"
paths = ["/srv/checkouts/rf-labs"]
```

`site-labs` and `rf-team-labs` are the user's own labels for two unrelated lab repositories. The name is the only thing a project and a user agree on.

Project file:

```toml
[[lab.sources]]
key = "site-labs"        # the user's source of that name, at this position in the order

[[lab.sources]]
name = "virtual"
backend = "json"
paths = ["lab_data"]     # project-declared, as today
```

## 4. Rules

**R1. User entries.** The user file's `[lab]` table holds `sources` only. Each `[[lab.sources]]` entry there takes the keys a project's entry takes, with `name` required and unique in the file (`[a-z][a-z0-9_-]*`). `backend` may be any registered backend, built-in or custom.

**R2. The reference.** A project entry with **no `backend`** and a `key = "<name>"` entry is a reference to the user's source of that name. It carries no other key. A project references a name at most once, and a project-declared source may not take a `name` that the same project also references.
An entry that has a `backend` is never a reference: there `key` stays the backend's own option, as every key but `backend` and `name` is today. This keeps a custom backend that already has an option called `key` (an API key, say) working.

**R3. What a reference means.** A referenced user source behaves as if its entry were written in the project's file at the reference's position. It keeps the referencing project's place in the override order, inventory view, data profiles, `otto.project` and project scope. Three things differ:

- *Anchor.* Its relative paths anchor to otto's home, the rule for every path in the user file.
- *Origin.* An error in the user entry's options names the user file; an error in the reference names the project file.
- *Label.* It is `<project-name>/<name>`, and reports mark it as a user source. (A label is a command-line argument, so it holds no space or bracket.)

`LabSourceEnv.project_root` keeps meaning "the project the source belongs to": it is identity for render scope, last-good state, publication, inspection and inventory views. `LabSourceEnv` gains the anchor directory, which defaults to the project root; the one shared anchoring function reads it. `LabSourceEnv` is built in one function (it is built in three places today). The custom-backend guide's example moves from `env.project_root` to the anchor, so a custom backend used as a user source anchors correctly.

**R4. Resolved in one place.** One function turns a project's entries, declared and referenced, into prepared sources. It runs at the prepare step, not at settings parse, because a reference has no backend until the user entry is read.

**R5. Never read unless referenced.** The user file's `[lab]` table is kept unvalidated when the user file loads; its envelope is checked only when some active project has a reference. A user source no active project references is never prepared and never read. So a mistake in a user lab entry cannot turn the cache off or fail a project that references nothing. A user file that cannot be read or parsed at all still behaves as it does today.

**R6. Refusals.** Each is the reason of the standard source construction error:

- *Not declared:* names the project source, the user file's real path, and prints the entry to add with `<path to your clone>` left to fill in.
- *Matches no file:* a referenced source read by the `json` file rule (the `json` backend, or a backend registered over it) whose entries match no file at all is refused at prepare, naming the resolved entries. A project-declared `json` source keeps skipping a missing entry, as documented; a user source that reads nothing is a wrong path or branch. `jsonnet` already refuses.
- *Malformed:* a reference's `key` beside another key, a name referenced twice, a name both declared and referenced, a reference or a nameless entry in the user file. Each names the key and the file.

**R7. Blast radius.** A failed reference fails as any source whose options do not parse fails today: `otto --help`, TAB and lab-free commands work; `--list-labs` shows the error on that project's panel and exits 0; every lab load for a selection containing the project fails; `otto init`'s doctor reports it under the lab area. A failed reference never authorizes a partial lab load.

**R8. jsonnet as a user source.** `paths` and `import_paths` anchor alike. The default `import_paths` (`lab_data/lib`) would land in otto's home, so a user-level `jsonnet` source must state `import_paths` (`[]` is allowed) and is refused otherwise. Import protections apply unchanged wherever the paths lie.

**R9. Caches.** The completion cache's section digests and the shim's key set already include the user file's identity. The persisted tunnel scope key does not, and gains it. In-process memos must hold after `otto init` edits the user file in the same process (its editor already clears the user-settings memo). The protected-file catalog does not change. A warm TAB reads no lab file and adds only constant work. The 60-second window in which a TAB does not see a settings edit is the one a project settings edit has today, and is not changed here.

**R10. Reporting.** `otto init`'s doctor and `otto cache info` mark a referenced source as the user's and list the files it read. Output for sources that are not references is unchanged.

**R11. Library path.** `otto.load_lab(search_paths=...)` with no project reads nothing from the user file's `[lab]` table.

## 5. Several projects referencing one user source

With several projects active, the process-wide source list is every project's list concatenated, and a later source replacing an earlier one's element warns. Two projects that reference the same user source each get their **own instance**: a source belongs to one project, which chooses its inventory view, profiles and template name, and sharing one would read the files under the first project's view and reverse the second project's declared order.

Each load would then warn once per shared element. So a `LabSource` carries the user entry's name, and the override warning is skipped when both sources come from the same user entry **and** contribute the same thing (the same machines for an element, by the comparison the jsonnet override rule already uses; the same declaration for a lab). Order and every policy check are unchanged; a real difference between the two projects' views still warns.

Two projects naming one absolute path today behave as before: read twice, one warning per element.

## 6. `otto init`

Flag-driven, with no new prompt, so scripted runs do not change.

- `otto init --lab-source NAME=PATH` scaffolds the project's settings with a reference to `NAME`, and **only** that: no example `lab_data` source and no example lab files. The project-declared source is left as a commented block to add when there is lab data coupled to the project. An existing `settings.toml` is never rewritten; init prints the reference to add.
- If the user file declares no source `NAME`, init adds a `json` entry with `paths = ["PATH"]`, through the one user-file editor that exists (the one behind `otto cache disable`, which preserves the file and writes atomically), and says what it wrote. An existing entry of that name is left alone and reported.
- `PATH` is read as a path typed at a shell: a relative `PATH` is anchored to the directory otto was run from before it is written, keeping the symlink spelling of `PATH` itself; `~` and absolute values are written as given. (Written as typed, a relative path would anchor to otto's home, R3.) A `PATH` that does not exist is refused as a usage error before anything is written, so a mistyped path cannot be left behind in the user file; an existing entry of that name with other paths is reported with both values.
- Without the flag, init scaffolds today's project `lab_data` source, byte for byte, and its next-steps text gains one line naming the flag.
- `--lab-source` is refused together with `--lab` or `--inline-hosts`.
- The quickstart example projects stay project-declared. They ship their lab files so they run with no other setup, and each says so.

## 7. Approaches considered

- **A. User-level named sources referenced by a project** (this document; the maintainer's choice). Strongest decoupling: a project knows a name and nothing else. Works for any backend. Mirrors `[[inventories]]`, which are declared by name in the user file and referenced by name. Cost: the paths into a clone live in each user's unshared file, so a layout change in the lab repository means each user edits their file. The lab repository's README carrying the snippet, and `otto init --lab-source`, soften that.
- **B. Named directories in the user file with `root = "<name>"` on a project source.** The project's committed `paths` still encode the lab repository's layout, so it decouples location only, and it serves file backends only.
- **C. One unnamed user root and a boolean.** Rejected by the maintainer: cannot serve two repositories.
- **D. An environment variable or `${VAR}` in `paths`.** `${sut_dir}` was removed from settings on purpose; a variable is invisible in listings and gives no place to say what to add.
- **E. User sources applied to every project without a reference.** A project's lab view would depend on sources it did not name.

## 8. Documentation

- `docs/configuration/host-sources.md` leads with the user-level source and the reference. The project-declared source follows as the coupled-data case. The rule for choosing is stated once, there. It also says that a shared lab file's bare inventory references resolve through each referencing project's inventory view, so a project that refuses bare references drops them.
- `docs/configuration/settings.md`: `[[lab.sources]]` under user-level settings. Two sentences there change: that `[lab]` in the user file is an error, and that otto writes the user file only for `otto cache disable`.
- Templating pages: a user-level `jsonnet` source and its required `import_paths`; "no lab file under an import root" repeated for a shared repository.
- `docs/extend/lab-source-backends.md`: the anchor in `LabSourceEnv`.
- Setup tracks and any page whose first `[[lab.sources]]` example is project-declared are re-ordered or link the rule.
- `otto schema`, the `otto init` template comments, `docs/cli/init.md`.

## 9. Testing

- One function resolves a project's entries. One test drives a declared entry and a reference to an identical user entry through it and expects the same hosts, differing only in anchor, origin and label.
- A project with no reference: a malformed user `[lab]` table does not fail it, and it stats nothing under an unreferenced user source's paths.
- Each R6 refusal through `--list-labs`, a lab load and the init doctor; the R7 radius (help, TAB and a lab-free command still work).
- An entry with `backend` and a `key` option reaches the backend untouched.
- Two projects referencing one user source: no override warning when their views agree; the warning when they differ; each project's declared order kept.
- Caches: edit the user entry between two loads and two cold TABs; the second answers from the new paths. The tunnel key changes with the user file.
- A user-level `jsonnet` source without `import_paths` is refused; with it, imports resolve and an escape is refused as today.
- `otto init --lab-source`: writes once, leaves an existing entry alone, scaffolds the reference, and a later load in the same process sees the entry.
- Docs examples run under the existing docs example tests.

## 10. Left to the builder

Internal names, exact refusal wording within R6, where the resolver lives, and the commit split within one pull request.

## 11. Maintainer rulings on what the reviewers left open

1. **The reference key is spelled `key`:** `key = "<name>"`. R2 recognises a reference by the missing `backend`, so a backend option of the same name is unaffected.
2. **The same-source warning (§5) is suppressed in this change.**
3. **One pull request** carries this spec, the core and `otto init`. (As built: the spec commit and one product commit. The core and the `otto init` work share the user-file module, the init doctor, the settings page and the API snapshot, so they do not separate into two commits that each stand alone.)
