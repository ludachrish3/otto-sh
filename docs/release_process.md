# Release Process

This is the runbook for cutting an otto release. Two make targets run on your
machine, `make release` and `make release-tag`, and the `release.yml` workflow
does the rest on GitHub. You never edit a version string or upload an artifact
by hand.

At a glance:

```bash
git fetch origin main
git checkout -b release/next FETCH_HEAD
git push -u origin release/next
make release          # about an hour; opens the release pull request
# review the pull request, then press "Rebase and merge" once CI is green
make release-tag      # tags main's tip; the tag push publishes the release
```

## Overview

otto keeps a static version in `pyproject.toml`. The release raises it with
[bump-my-version](https://callowayproject.github.io/bump-my-version/), and
regenerates `CHANGELOG.md` from the
[Conventional Commits](https://www.conventionalcommits.org/) history with
[git-cliff](https://git-cliff.org/) (configured in `cliff.toml`). GitHub
Actions publishes to PyPI through PyPI **trusted publishing** (OIDC), so the
repository holds no long-lived upload token.

The distribution is named `otto-sh`; the command it installs is `otto`.

## Cutting a release

`main` takes no direct push, so a release lands like any other change:
through a pull request (see
[Gating a branch before it lands](contributing.md#gating-a-branch-before-it-lands)).
A release takes four steps and about an hour and a half end to end: `make
release` (about an hour), the release pull request's CI (about 25 minutes)
and the merge, then `make release-tag`, which tags at once.

Before you start, land any open pull requests that widen a dependency bound
(the rule is in {ref}`Dependency updates <dependency-bounds>`). Otherwise the
release ships a bound that excludes a version already on PyPI.

### Step 1: branch from main's tip and push the branch

```bash
git fetch origin main
git checkout -b release/next FETCH_HEAD
git push -u origin release/next
```

The version is not known yet, so the branch name does not carry one. The
branch's tree is identical to `main`'s, so the pre-push hook passes it with an
empty range. `make release` refuses to start from anywhere else (see
`release-preflight` below).

Commit subjects since the last tag should follow Conventional Commits, so that
git-cliff can sort them into the changelog and count them toward the version.

A landing never writes a coverage stamp. If you would rather not have `make
coverage` run inside `make release`, run it on this tip now (see
[the coverage stamp](contributing.md#the-coverage-stamp)).

### Step 2: run make release

`make release` validates and prepares everything locally, then opens the
release pull request:

```bash
make release                         # the commit history decides the version
make release BUMP=minor              # raise the bump to minor or major; a lower BUMP= is refused
make release NEW_VERSION=0.4.0rc1    # an explicit version, such as a prerelease
```

#### How the version is chosen

`scripts/release_bump.py` decides the version. It reads
`git-cliff --bumped-version`, which counts the commits since the last tag
under `cliff.toml`'s `[bump]` section (the *census*), and it never lets you
lower that answer:

- otto is before 1.0 and follows the Cargo and npm convention: while the
  major version is `0`, a breaking commit (one marked `!`) bumps the minor
  version, and every other release-worthy commit bumps the patch version.
  `cliff.toml` encodes this as `breaking_always_bump_major = false` and
  `features_always_bump_minor = false`. At 1.0, both flip to `true` and a
  breaking change bumps the major version.
- A plain `make release` therefore always ships at least what the commit
  history demands.
- `BUMP=minor` or `BUMP=major` may raise the census. A `BUMP=` below it is
  refused, and the refusal names the commits that require the higher bump.
- `NEW_VERSION=` sets the version outright. It is meant for a prerelease,
  whose exact number is your call, so it warns but never refuses.

The census is cross-checked against the release event model in
`scripts/release_events.py`, and the release is refused when:

- the census is only a patch bump although a breaking commit exists since the
  last tag (git-cliff and the model disagree); or
- a correction since the last tag does not validate (see
  [Repairing a missing mark](contributing.md#repairing-a-missing-mark)).

`NEW_VERSION=` skips the first check and turns the second into a warning.

#### What make release runs, in order

`make release` runs its cheap stages first, so a cheap failure costs minutes
rather than the hour the test stages take. It runs only what no other run on
the same tree has already proved.

1. **The coverage stamp check.** The
   [coverage stamp](contributing.md#the-coverage-stamp) is checked once,
   before anything is built, and the answer is kept for the coverage stage
   (step 6). A dirty tree, a virtual environment on anything but the primary
   Python, or a command-line variable other than `BUMP=` or `NEW_VERSION=`
   stops the release here.

2. **`release-preflight`.** It refuses four things, naming what it found:

   - `main`, or a detached `HEAD`. The release lands through a pull request,
     so it needs a branch.
   - Commits not yet pushed to the branch's upstream, or a branch with no
     upstream.
   - A branch that is not the fetched `main`'s tip. The release certifies the
     tree `main` will carry once its pull request merges, so it starts from
     exactly that tree.
   - Untracked files under `docs/`, `src/`, `tests/` and `schemas/`. The
     release builds and tests the checkout in place, so it would read them
     although no commit carries them and CI never sees them. Commit, ignore or
     move each one, then run the release again. (An untracked file under
     `src/` or a test root is usually refused one step earlier, by the stamp
     check, in its own words; the remedy is the same.)

   It then clears gitignored run output that the release regenerates anyway:
   `reports/*-observations`, `tests/project5/build`, `tests/project_ctr/build`,
   and any directory under `src/otto/` that holds only `__pycache__` (it would
   import as a namespace package).

   Last, it checks the live `main` ruleset (15843311) and the repository's
   merge settings against the committed expectation
   (`tests/unit/test_landing_ruleset.py`), so it needs `gh` authentication and
   the network. You can run `make release-preflight` by hand at any time.

3. **The pending record.** `release_record.py pending` reads `main`'s CI
   verdict on `HEAD` once. Only when that run is green does it write
   `reports/release/record.json` with the state `pending`; a run that later
   fails anywhere leaves a pending record, never an older certificate. It does
   not wait, and it refuses with one of these messages:

   `main's CI on <sha> is still running; wait for <run url>`
   : Run the release again once that run finishes.

   `main's CI on <sha> is not green: <failed jobs>; <run url>`
   : Fix `main` through a pull request (or re-run a job that failed for a
     reason outside the tree), then branch from the new tip.

   `main's CI on <sha> cannot be read: …`
   : Usually `gh` authentication or the network. Fix it and run again.

   On green it prints one `skipped <leg>: proved by <jobs> in <run url>` line
   for each leg that CI already proved, and does not run those legs again.
   The list of legs is in
   [What the release trusts CI for](architecture/quality-gates.md#what-the-release-trusts-ci-for).

4. **`clean-dist`, `clean-web-assets` and `web-install`.** The web bundles are
   removed so that the first stage that needs them rebuilds them, once.

5. **`budget-delta`.** The import-budget delta against the previous tag (see
   [The import-budget delta](#the-import-budget-delta) below).

6. **The coverage stage.** When the stamp check found no valid stamp for
   `HEAD`'s committed tree, the release runs `make coverage` (the 96 % floor,
   lines and branches, with the hostless and bed suites judged together in one
   process) and checks the stamp again.

7. **`nox-release`.** The release's canary bed leg: the bed half of `make
   coverage`'s selection on the canary Python (3.14), pass or fail. The
   hostless halves on the canary and the middle Pythons are CI's, and the
   primary Python's session is what the stamp proves.

8. **The two matrix stages, `release-matrix` and `release-kmodcov-matrix`.**
   Each runs its verification lane (`make conformance-bed` and `make
   kmodcov`), which refuses a downgrade against the committed matrix. It then
   copies the judged candidate over `schemas/support_matrix.json` or
   `schemas/kmodcov_matrix.json` and commits it when it differs. These are
   the only stages that write a matrix on their own. A cell's `as_of` is the
   date the cell was last measured, so it is normally the release that
   certified it (a by-hand fold or edit re-dates the cell in its own commit).

9. **`release-campaign`.** Every lane the default gates exclude, run once
   each: stability (all tiers), the console-release bed proof, the dashboard
   soak, hermetic conformance over every cell, and the BusyBox artifact tier.
   The chaos lanes are not part of it; they run on demand only. What the
   campaign is for is described under
   [the last two rows are the point](architecture/quality-gates.md#the-last-two-rows-are-the-point).

10. **`docs`.** Built once, after the matrix stages, so it renders the
    matrices the release just certified. (`main`'s CI already built the docs
    once on this tree, so that build is not repeated.)

11. **The changelog, the bump and `wheel-check`.** The changelog is
    regenerated at the new version (`git-cliff --tag vX.Y.Z -o CHANGELOG.md`),
    bump-my-version raises the version in `pyproject.toml` and `uv.lock` and
    commits it (with no tag: the tag waits for the merge), and `wheel-check`
    builds `dist/`.

The run needs the dev VM with the lab VMs and the Zephyr guests up, and
**exclusive use of the bed**: the campaign holds the bed lease. The campaign
alone takes about 26 minutes (stability about 7, the console-release bed
proof about 17, and the soak, conformance and BusyBox tiers about 2 together).

#### When a stage fails

A red lane before the bump stops the release before any version commit.

- The two matrix stages may already have committed a refreshed matrix on the
  branch. That commit is correct, but `release-preflight` refuses a branch
  that is not `main`'s tip. Land the matrix commit through its own pull
  request, then start the release again from the new tip.
- `wheel-check` is the one stage after the bump. A red `wheel-check` leaves
  the bump committed on the release branch, unpushed, with the record still
  `pending`. That bump never reached `main`, so this is not a case for
  [the recertification run](#release-recertification), which recovers a bump
  `main` already carries. Instead, reset the branch to `main`'s tip (`git
  reset --hard origin/main`), land the fix for what `wheel-check` reported
  through its own pull request, and start the release again. The census
  arrives at the same version.

#### What happens on green

On green, the run certifies its head in the record (the commit, its tree and
the version) and lands the branch like any other branch:

1. `make gate-tip`. Usually this is `make check-breaking` alone, because the
   re-dated matrices and the bump stamp nothing; a matrix whose verdicts
   improved also earns the static lanes.
2. `git push -u origin <branch>`.
3. `make gate-status`.
4. `gh pr create --title "chore(release): vX.Y.Z"`, with the changelog
   section as the body.

It records the pull request's URL (the record's `landed` state) and prints:

```text
opened <url>: rebase-merge it, then run: make release-tag
```

### Step 3: merge the release pull request

Review the diff (the changelog, the bump and the certified matrices) and press
**Rebase and merge** once its CI and the `local-gate` status are green.

Nothing else should land while the release pull request is open, nor until the
tag is pushed: `make release-tag` tags only the tree the run certified.

### Step 4: run make release-tag

Run `make release-tag` from the same checkout, right after the merge. It tags
`main`'s tip and pushes the tag, which starts the release workflow (see
[What the tag push triggers](#what-the-tag-push-triggers)). It refuses, in this
order, unless:

- the record is `certified`, `landed` or `tip-certified`. A missing record,
  or a `pending` one (a run that never finished), is refused before anything
  touches the remote.
- `main`'s tip tree is the record's tree, and its `pyproject.toml` carries the
  record's version. A rebase-merge changes the commits but never the tree, so
  a different tree means something else landed.

It does not wait for `main`'s CI on the merged commit. That tree is the one
`make release` certified, `make gate-tip` gated and the release pull request's
CI passed before the merge, and the tree check refuses any other. Another CI
run on `main` would test the same files again.

The tag's name and message come from `tag_name` (`v{new_version}`) and
`tag_message` (`Release v{new_version}`) under `[tool.bumpversion]` in
`pyproject.toml`. If an earlier run created the tag but failed to push it, the
local tag is pushed again when it names `main`'s tip with that message. A
local tag of that name on anything else is refused, with `git tag -d <tag>` as
the remedy.

(release-recertification)=

### Recovery: the recertification run

If something else lands between `make release` and the merge, `main`'s tip
tree is no longer the record's tree, and `make release-tag` refuses:

```text
release-tag: main's tip tree <tree> is not the certified tree <tree>: something else landed; run the recertification (docs/release_process.md)
```

The bump is already in `main`'s history, untagged, so the release cannot
simply be repeated. Instead:

1. Branch from `main`'s tip again, as in step 1, under another name such as
   `release/recert`.
2. Run `make release`. It sees that the remote has no tag for the current
   version and that the census names that same version, and runs in
   **recertification mode**: every validation stage as usual, the matrices
   certified and committed when they changed, the changelog regenerated for
   the same version and committed when it changed, and **no bump**.
3. Finish in one of two ways:
   - When the run committed nothing, there is nothing to merge. It certifies
     `main`'s tip itself (`tip-certified`) and prints `main's tip is
     certified; run: make release-tag`.
   - When it committed something, the branch lands through its pull request
     as in step 2, and `make release-tag` follows the merge.

If the census is above the current version (a breaking change landed between
the bump and the merge), the run is an ordinary release that bumps again. A
census below the current version is refused.

A [hotfix](contributing.md#hotfix) that leaves `main`'s CI red blocks the
release until its follow-up lands: the pending record requires green CI on
the tip the release starts from.

### The import-budget delta

`make budget-delta` measures the previous release tag and `HEAD`: file
operations per surface, on every nox interpreter. It stops the release on any
growth that nothing approved. How it measures (pristine worktrees, the
confirming pairs, the caches) is in
[The import budget](contributing.md#the-import-budget); this section covers
what the release needs from you.

#### The approvals file

Approvals live in `tests/unit/import_budget/approved_growth.json`, committed
like any source. A file that approves one growth looks like this:

```json
{"base": "v0.20.0", "entries": [
  {"surface": "run", "minor": "3.12", "buckets": {"site:yaml": 14}, "why": "run now reads YAML suites"}
]}
```

`base`
: The release tag the entries were written against.

`entries`
: Each entry names a `surface`; optionally one Python `minor` (without it, the
  entry holds on every minor); the `buckets` that may grow, each with the most
  it may grow by; and a `why`.

An entry approves a growth when every bucket that moved is named and within
its amount. A bucket the entry does not name may move only by the
measurement's noise.

Entries are **in force** while `base` is the tag the delta measures against.
Once a newer tag exists, every entry is **spent**: it is printed as a `NOTE`
and approves nothing. The file is not emptied for you, so prune spent entries
in the next approval you commit. An entry that nothing grew for is printed as
an unused `NOTE`, never a stop. A `why` still holding the printed placeholder
is refused.

#### A stop

The delta judges every Python minor first, then prints one `STOP:` block. It
has one line per surface that grew beyond its approval, the paths that moved
under it, and then `to approve, write
tests/unit/import_budget/approved_growth.json:` followed by the complete file:
the entries the run used plus the ones the stops call for.

To clear it:

1. Replace each new `why` with the real reason.
2. Land the file through an approval pull request to `main`. CI's
   `import-budget` job judges it; a commit that changes only the approvals is
   judged without measuring (see
   [The import budget](contributing.md#the-import-budget)).
3. Once it merges, cut a **new** release branch at the new `main` tip and run
   `make release` again.

Do not commit the file on the release branch: `release-preflight` refuses a
branch that is not `main`'s tip.

#### A stop that is not growth

`the generated project does not run at <tag>` means the harness's generated
project could not dispatch under the previous release, so no project surface
was judged. No approval lifts it; an approvals file that the `STOP:` block
prints covers growth on the other surfaces only. Make the project load on
both sides (its lab is `tests/_fixtures/budget_project_lab.json`; see
[The import budget](contributing.md#the-import-budget)), land that through a
pull request, and release from the new `main` tip.

A single surface that the previous release cannot run for its own reason (a
verb added since) is a `not measurable` line, not a stop.

#### Numbers from the other environment

When `reports/budget/other/<minor>.json` holds the other environment's records
for that minor (CI's `budget-<minor>` artifact, placed there by hand), each
grown surface's stop line is followed by an `other environment:` line with
that environment's numbers. An approval applies to both environments, so when
they measure a bucket differently, approve the larger amount and say so in
the `why`.

The `other` bucket is the usual case. It holds every path under no measured
root, and its machine-dependent part (the interpreter install, the loader's
shared libraries, locale and OpenSSL configuration) is laid out differently on
CI's x86_64 runner and the aarch64 dev VM. The same tree can therefore grow it
by an operation or two more on one of them. A pull request's approval is
written from CI's numbers alone, so the larger figure usually first shows up
as a release stop on the dev VM, with the `other environment:` line beside it.

The same delta runs on every pull request whose diff can move the budget,
against the release tag nearest its merge base, so most growth is approved in
the pull request that causes it (see
[the CI job table](architecture/quality-gates.md#what-binds-each-gate)).

(landing-import-budget-context)=

### Landing the import-budget certificate

The `import-budget` job is a required status check in `main`'s ruleset. When a
pull request adds or removes a required check, the maintainer edits the `main`
branch ruleset on GitHub (**Settings → Rules → Rulesets**), adding or removing
the check (here `import-budget`), and updates `.github/required_contexts.json`
at the same time as the merge. `tests/unit/test_landing_ruleset.py` pins the
ruleset against that file, and `make release-preflight` runs the pin, so a
ruleset and a file that disagree stop the next release at its first stage.

The `timeout-minutes` of the `import-budget-delta` legs in
`.github/workflows/ci.yml` is a placeholder until a leg has run: the first
measured leg's time sets it, in a follow-up change.

## What the tag push triggers

Pushing a `v*` tag starts
[`.github/workflows/release.yml`](https://github.com/ludachrish3/otto-sh/blob/main/.github/workflows/release.yml).
Its jobs:

| Job | Needs | Does |
| --- | --- | --- |
| `guard` | — | Lets only final-version tags through, and checks that the tag's commit is on `main` |
| `build` | `guard` | Builds and smoke-tests the sdist and wheel (`make wheel-smoke`) |
| `docs` | `guard` | Builds the HTML docs and packs the two documentation tarballs |
| `publish` | `guard`, `build` | Uploads the distribution to PyPI |
| `github-release` | `guard`, `build`, `docs` | Creates the GitHub Release with the artifacts and release notes |

**guard.** Only a tag matching `vX.Y.Z` (the pattern
`^v[0-9]+\.[0-9]+\.[0-9]+$`) goes on to PyPI. A prerelease tag such as
`v0.4.0rc1`, `v0.4.0a2`, `v0.4.0b1` or `v0.4.0.dev0` is skipped here; those
belong to the [TestPyPI dry-run](#testpypi-dry-run). For a final tag, the job
then checks that the tag's commit is on `main` (an ancestor of
`origin/main`). It does not read `main`'s CI on that commit: `make
release-tag` tags only the certified tree, which passed its local gate and its
pull request's CI before the merge. A tag made by hand off `main` publishes
nothing.

**build.** On Python 3.10, the job runs `uv sync` and `make web-install`, then
`make wheel-smoke`, and uploads `dist/` as an artifact.

- `make wheel-smoke` first runs `make wheel-check`. That builds the web
  frontends (they ship inside the wheel for air-gapped labs), runs the
  air-gap and brand gates, runs `uv build`, and asserts what the wheel embeds,
  including the `py.typed` marker described in the
  {doc}`library docs <extend/python-library>`. The build backend itself
  refuses a wheel without the web assets, so a bare `uv build` without the web
  step fails rather than publishing a package with no frontend.
- It then installs the wheel over otto's runtime dependencies alone (no dev
  group, nothing from `src/`) twice: once at the locked versions (nox session
  `wheel_smoke`), and once with every direct dependency pinned to the minimum
  `pyproject.toml` declares, on Python 3.10 (`wheel_smoke_floors`).
- Each time, `scripts/wheel_smoke.py` checks that the installed otto is the
  built wheel, file for file against the wheel's `RECORD`; renders a template
  that imports the installed `otto.libsonnet` under the Jsonnet binding the
  host's marker installs; imports every module; runs every third-party import
  statement in otto's source (function-local ones too); and runs `otto test`,
  with pytest's plugin autoload on and off.

Every other lane runs an editable otto in the dev virtual environment, where a
development dependency can hide something an installed otto lacks. (The import
budget also measures an editable otto, but in a runtime-only environment.)
CI's `wheel-smoke` job runs the same target on every push.

When only `wheel_smoke_floors` is red, a minimum in `pyproject.toml` is lower
than otto needs. Either the floors do not resolve (uv's error names the
package whose minimum another one outgrows, or a minimum that is a yanked
release), or the smoke fails on an import that names the package. Raise that
minimum to the lowest version that passes, run `uv lock`, update the table in
{doc}`dependencies`, and run `make wheel-smoke` again. Do not change the lock
to fix it: the locked install was already green. If the failing package is
not one `pyproject.toml` declares, a new release of a transitive dependency
broke at the floors (this session resolves transitive dependencies fresh,
where the locked one does not). Raise the direct minimum that lets the bad
release in, or declare that package with a minimum of its own. The nightly
`unit-floors` lane runs the unit suite at the same floors and is triaged the
same way.

The nightly `packaging-offline` jobs prove the
{ref}`air-gapped install <air-gap-download>` on each platform its Step 1 names
and on every supported Python (nox session `packaging_offline`): Step 1's `pip
download` of the built wheel for that platform's tags, a fresh virtual
environment that installs it with no index, and the same identity check and
library render. Then they prove the page's
{ref}`project inside the gap <air-gap-create-project>`: a project whose
`environments` is the cell's platform and whose `requires-python` is that one
Python runs `uv add otto-sh` offline from the same directory, and its `.venv`
gets the same check. A red cell whose download fails names the dependency that
no longer ships a wheel for that platform and Python; a red `uv add` names the
package the lock could not find; a red render names the binding. The
platforms, their tags and their bindings are one table, `OFFLINE_CELLS` in
`noxfile.py`.

**publish.** Downloads the `dist` artifact and uploads it to PyPI through
OIDC, gated by the `pypi` GitHub environment.

**docs.** Builds the HTML documentation on a clean runner, with the full
history and every tag (`fetch-depth: 0`), and packs the two tarballs that
{doc}`installation` promises. It runs in parallel with **build** and
**publish**:

1. Builds the React dashboard (`make web`) and installs Playwright's Chromium,
   which the docs' media capture needs.
2. Builds the HTML with `uv run sphinx-build -E -a -W -b html docs/
   docs/_build/html`.
3. Derives the offline copy, whose external documentation links are rewritten
   to relative paths for readers inside an air gap:
   `uv run python scripts/relativize_docs_links.py docs/_build/html
   docs/_build/offline`.
4. Packs `otto-docs-<version>.tar.gz` (live links) and
   `otto-docs-offline-<version>.tar.gz` (relative links), each with `otto/` as
   its top-level directory.

**github-release.** Generates release notes with git-cliff (`--latest --strip
header`, using `cliff.toml`) and creates the GitHub Release for the tag,
attaching the wheel, the sdist and the two documentation tarballs.

### If the docs job fails

`make release` builds the docs before it bumps the version, on the same tree
`main`'s CI already built them on, so a documentation error normally stops the
release locally and no tag is ever cut. A failure on the runner therefore
points to an environment problem there (npm, apt, the Chromium install, a
network blip), not to broken documentation.

**publish does not depend on docs, deliberately.** A hiccup while packing a
documentation tarball must not block the one irreversible step of the release.
The cost is that such a run publishes to PyPI without creating the GitHub
Release. Nothing is stuck; recover with whichever of these fits:

1. **Re-run the failed jobs**, with `gh run rerun <run-id> --failed` or the
   button in the Actions tab. The re-run targets the same tag, and **publish**
   is not re-run because it already succeeded, so PyPI is never uploaded to
   twice. When **docs** passes, **github-release** creates the release.
2. **Create the release by hand.** The tag already exists on GitHub, so this
   creates the missing release rather than editing anything:

   ```bash
   gh release create vX.Y.Z --verify-tag --notes-file <notes> dist/*.whl dist/*.tar.gz
   ```

3. **Attach the tarballs to an existing release.** Build them locally with the
   same commands the job runs, then upload them:

   ```bash
   make docs
   uv run python scripts/relativize_docs_links.py docs/_build/html docs/_build/offline
   tar -C docs/_build -czf otto-docs-X.Y.Z.tar.gz --transform 's,^html,otto,' html
   tar -C docs/_build -czf otto-docs-offline-X.Y.Z.tar.gz --transform 's,^offline,otto,' offline
   gh release upload vX.Y.Z otto-docs-*.tar.gz
   ```

Never move a pushed tag to retry a release. If a tagged commit really does
carry broken documentation, ship the fix as the next patch version.

## TestPyPI dry-run

To rehearse a release without touching production PyPI, dispatch
[`release-testpypi.yml`](https://github.com/ludachrish3/otto-sh/blob/main/.github/workflows/release-testpypi.yml)
from the Actions tab (`workflow_dispatch`). It builds and uploads to TestPyPI
through the `testpypi` environment. Prerelease versions, such as `0.4.0rc1`,
are the natural fit for this path.

## Documentation publishing

GitHub Actions does **not** build or publish the hosted documentation at
[otto-sh.readthedocs.io](https://otto-sh.readthedocs.io). Read the Docs builds
it independently, from its own webhook, using
[`.readthedocs.yaml`](https://github.com/ludachrish3/otto-sh/blob/main/.readthedocs.yaml)
(`sphinx-build -W`, so a warning fails the build).

Read the Docs builds both the tracked branch and the `v*` release tags, and
serves them under separate URLs:

| URL | Serves |
| --- | --- |
| `/en/latest/` | The tracked branch. This is the **default**: the bare `otto-sh.readthedocs.io` redirects here. |
| `/en/stable/` | The highest release tag by semantic-version ordering (not the most recently created tag). |
| `/en/v%OTTO_VERSION%/` | That specific tag, pinned. |

A documentation change reaches `/en/latest/` as soon as it lands on the
tracked branch, independent of any PyPI release. It reaches `/en/stable/` only
when a release is tagged.

Because the default is `latest`, a reader arriving at the bare URL lands on
development docs without having picked a version. Those builds therefore carry
a dismissible banner that says so and links to `/en/stable/`, and their page
title gains a `+dev` marker (`otto %OTTO_VERSION%+dev documentation`). Both
come from
[`scripts/docs_build_stamp.py`](https://github.com/ludachrish3/otto-sh/blob/main/scripts/docs_build_stamp.py),
which classifies the build from Read the Docs' environment variables and falls
back to `git describe`. Nothing here needs doing at release time: tagging is
what flips it.

The release-notes pages are rendered at build time from tagged git history, so
every docs build needs the full history and every tag. The `docs` jobs in
`ci.yml` and `release.yml` check out with `fetch-depth: 0`, Read the Docs
unshallows the clone in a `post_checkout` job, and the renderer refuses a
shallow checkout rather than publish partial notes. Pushing the release tag is
what adds its page; `make docs` rebuilds when the set of tags changes.
