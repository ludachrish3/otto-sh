# Release Process

This is the runbook for cutting an otto release. The mechanics are driven by
`make release` and `make release-tag` locally and the `release.yml` workflow on GitHub — you should
not need to edit version strings or upload artifacts by hand.

## Overview

Otto uses a static version in `pyproject.toml`, bumped by
[bump-my-version](https://callowayproject.github.io/bump-my-version/), and a
`CHANGELOG.md` regenerated from [Conventional Commits](https://www.conventionalcommits.org/)
history by [git-cliff](https://git-cliff.org/). Publishing to PyPI happens in
GitHub Actions via PyPI **trusted publishing** (OIDC) — there are no long-lived
tokens in the repository.

The distribution name is `otto-sh`; the installed CLI command is `otto`.

## Cutting a release

`main` takes no direct push, so a release lands like any change: through a
pull request ([Gating a branch before it
lands](contributing.md#gating-a-branch-before-it-lands)). It takes four steps:
`make release` (the long one: it runs every test stage and waits for GitHub's
lanes), the release pull request's CI (about 25 minutes) and the merge, then
`make release-tag`, which tags at once.

Before step 1, land the outstanding dependency bound-widening pull requests
(the rule is in {ref}`Dependency updates <dependency-bounds>`), so the release
does not ship a bound below a version that was already out.

1. **Branch from `main`'s tip and push the branch.**

   ```bash
   git fetch origin main
   git checkout -b release/next FETCH_HEAD
   git push -u origin release/next
   ```

   The version is not known yet, so the branch name does not carry it. The
   push is a tree identical to `main`'s, which the pre-push hook passes with
   an empty range. `release-preflight` refuses to start anywhere else (see
   below). Commit messages since the last tag should follow Conventional
   Commits so git-cliff can classify them in the changelog. Do not run
   `make coverage` beforehand to save time: `make release` always runs it
   itself, on this commit.

2. **Run `make release`.** This validates and prepares everything locally,
   then opens the release pull request:

   ```bash
   make release              # git-cliff's conventional-commit census decides the version
   make release BUMP=minor   # raise the census's bump (minor / major) -- a LOWER BUMP= is refused
   make release NEW_VERSION=0.4.0rc1   # explicit version, e.g. a prerelease
   ```

   The version is decided by `scripts/release_bump.py`, which reads
   `git-cliff --bumped-version` (driven by `cliff.toml`'s `[bump]` section) as
   the census, and never lets a human override it downward: otto is pre-1.0
   and follows the Cargo/npm convention that, while major is `0`, a breaking
   (`!`) commit bumps MINOR and everything else bumps PATCH, so a plain
   `make release` always ships at least what the commit history demands. A
   `BUMP=` below the census is refused with the offending commits named;
   `NEW_VERSION=` is the prerelease escape hatch and only warns, never
   refuses, since a prerelease's exact number is the human's call. At 1.0,
   `cliff.toml`'s `[bump]` section flips to standard semver (a breaking
   change becomes a MAJOR bump).

   The census is cross-checked against the release event model in
   `scripts/release_events.py`. A census that is
   only a patch bump while a breaking commit exists since the last tag is
   refused (git-cliff and the model disagree), and so is a correction since
   the last tag that does not validate (see
   [Repairing a missing mark](contributing.md#repairing-a-missing-mark)).
   `NEW_VERSION=` skips the first check and turns the second into a warning.

   `make release` runs its cheap stages first, so a cheap failure costs
   minutes rather than the time the test stages take. Of the work other runs did, it
   skips only what [the table of CI evidence](architecture/quality-gates.md#what-the-release-trusts-ci-for)
   names; everything else runs, whatever an earlier run did. `make -n release` is
   refused (its one recipe line would run while its stages did nothing, and start a
   real GitHub run). In order:

   1. **`release-preflight`** refuses, naming what it found:
      `main` or a detached `HEAD` (the release lands through a pull request,
      so it needs a branch); commits not yet pushed to the branch's upstream,
      or a branch with no upstream; a branch that is not `main`'s tip, fetched
      (the release certifies the tree `main` will carry once its pull request
      merges, so it starts from `main` exactly); and untracked files under
      `docs/`, `src/`, `tests/`, `schemas/` and `web/` (ignored files such as
      `web/node_modules` are not listed). The release builds and
      tests the checkout in place, so it would read them even though no commit
      carries them, and CI never sees them. Commit, ignore or move each one,
      then run the release again. What ties the release's tests to its
      commit is the commit itself, so the preflight also refuses a changed
      tracked file (staged or not), an ignored Python source under a test root,
      a virtual environment on another Python than the primary (3.10), and any
      variable on the `make` command line other than `BUMP=` and
      `NEW_VERSION=` (`COVERAGE_THRESHOLD=50` would weaken a gate). The
      preflight then clears the gitignored
      run output the release regenerates anyway: `reports/*-observations`,
      `tests/project5/build`, `tests/project_ctr/build`, and any `src/otto/`
      directory left holding only `__pycache__` (it would import as a
      namespace package). Last, it pins the live `main` ruleset (15843311)
      and the repository's merge settings against the committed expectation
      (`tests/unit/test_landing_ruleset.py`), so it needs `gh` auth and the
      network. You can run `make release-preflight` by hand.
   2. The **pending record**: `release_record.py pending` reads `main`'s CI
      verdict on HEAD once, and
      writes `reports/release/record.json` as `pending` only when that run is
      green (a run that fails anywhere later leaves a pending record, never an
      older certificate). A run that skipped its jobs because the pull request
      had [tested exactly the same](contributing.md#what-main-runs-after-a-landing)
      is judged by the pull request's run; if that cannot be shown,
      start `main`'s run again, which then runs everything. It does not wait. It refuses with one of:
      - `main's CI on <sha> is still running; wait for <run url>`: run the
        release again once that run finishes;
      - `main's CI on <sha> is not green: <failed jobs>; <run url>`: fix
        `main` through a pull request (or re-run a job that failed for a
        reason outside the tree), then branch from the new tip. With `it was
        cancelled; start that run again`, a newer landing cancelled the run:
        start it again and wait for it;
      - `main's CI on <sha> cannot be read: …`: usually `gh` auth or the
        network; fix it and run again.

      On green it prints one `skipped <leg>: proved by <jobs> in <run url>`
      line per leg CI proved; those legs are not run again. The list is
      [What the release trusts CI for](architecture/quality-gates.md#what-the-release-trusts-ci-for).
   3. **GitHub's bed**: `release_bed.py start` starts the `bed` workflow on
      the release branch for every lane of `gate_scope.HOSTED_LANES` and
      stores the run's id in the record (a run that does not test the
      commit the record trusts is refused). The run goes on beside the
      release's own stages. The lab tests must be green on both beds, so the
      release stops if either side is red (see
      {ref}`When GitHub's lanes are red <when-githubs-lanes-are-red>`).
   4. `clean-dist` and `clean-web-assets` (the web bundles are rebuilt once,
      by the first stage that needs them), then `web-install`.
   5. **`budget-delta`**, the import-budget delta against the previous tag
      (see [The import-budget delta](#the-import-budget-delta) below).
   6. The **coverage stage**: `make coverage` (the 96 % floor, lines and
      branches over the combined coverage of its three pytest runs, the
      dashboard, the parallel one and the serial one), always, whatever an earlier run did.
   7. **`nox-release`**, the release's canary bed leg: the bed half of
      `make coverage`'s selection on the canary Python, pass/fail. The
      canary's and the middle Pythons' hostless halves are CI's, and the
      primary's session is what `make coverage` just ran.
   8. The **matrix stage**, `release-kmodcov-matrix`.
      It runs its verify lane (`make kmodcov`),
      which refuses a downgrade against the committed matrix, then copies the
      judged candidate over
      `schemas/kmodcov_matrix.json` and commits it when it differs. This is
      the only stage that writes the matrix on its own. A cell's `as_of` is the date the cell was last measured; since only this stage writes the matrix on its own, that is normally the release that certified it (a by-hand fold or edit re-dates it in its own commit).
   9. The **release campaign** (`release-campaign`: every lane the default
      gates exclude, once each; its contents are described under
      [the last two rows are the point](architecture/quality-gates.md#the-last-two-rows-are-the-point)).
   10. **GitHub's judgement**: `release_bed.py wait` waits for the run to
       complete, bounded at four hours, and requires every lane green. Before
       each long stage the same judgement is made once without waiting
       (`release_bed.py check`), so a red lane, or a file changed since the
       start, does not cost the stages after it. At the end the checkout must still be the code GitHub tested: HEAD
       is the commit the record trusts, or differs from it in nothing but the
       matrix file the matrix stage commits; the tree has no change and no
       untracked file in the roots the preflight names. When all is green,
       `wait` writes the judged `HEAD` into the record (`bed_head`), and the
       artifact that holds what the run measured of the host conformance
       contracts (`bed_results`).
   11. **`docs`**, built once, after the matrix stage, so it renders the
       matrix the release just certified.
   12. The changelog is regenerated at the new version, the version in
       `pyproject.toml` and `uv.lock` is bumped and committed (no tag: the
       tag waits for the merge), and `wheel-check` builds `dist/`.
   13. **Certification** (`release_record.py certify`) needs the judgement: it
       refuses a record without GitHub's run, its measured results or the judged `HEAD`, and a
       `HEAD` that differs from the judged one in more than what the release
       writes after it (`CHANGELOG.md` and the files bump-my-version changes,
       read from `[[tool.bumpversion.files]]` as they stood at the judged
       commit), or that does not descend from it; in each of those files but the
       changelog, every line must be the judged line in its place or that line with
       the old version replaced by the new one, so a code change beside the bump,
       or a line that only moves, is refused. A
       checkout with a change, or an untracked file in the roots the preflight
       names, is refused too, and so is a `HEAD` that moved while it looked. A source commit made while `docs` or
       `wheel-check` ran is refused there, so it cannot ride into the certified
       commit.

   It needs the dev VM with the lab VMs and the Zephyr guests up and
   **exclusive use of the bed** (the campaign holds it), and the campaign
   adds about 25 minutes (the chaos lanes are not in it: the nightly runs
   them). A red lane before the bump stops the release before any version
   commit (the matrix stage may already have committed a refreshed
   matrix on the branch; that commit is correct, but `release-preflight`
   refuses a branch that is not `main`'s tip, so land it through its own
   pull request and start the release again from the new tip). `wheel-check`
   and the certification are the stages after the bump: a red `wheel-check`, or a
   certification that refuses, leaves the bump committed on the release branch,
   unpushed, with the record `pending`.
   That bump never reached `main`, so it is not a case for [the
   recertification run](#release-recertification), which recovers a bump
   `main` already carries: reset the branch to `main`'s tip (`git reset
   --hard origin/main`), land the fix for what `wheel-check` or the
   certification reported through its own pull request, and start the release again; the census
   bumps to the same version.

   On green the run certifies its head in the record (the commit, its tree
   and the version) and lands the branch like any branch: `make gate-tip`
   (it runs no lane, since the re-dated matrix and the bump stamp none: it posts
   `local-gate` and says that no local gate was needed), `git push -u origin <branch>`, `make gate-status`, and `gh pr
   create --title "chore(release): vX.Y.Z"` with the changelog section as its
   body. It records the pull request's URL (the record's `landed` state) and
   prints `opened <url>: rebase-merge it, then run: make release-tag`.

3. **Merge the release pull request.** The maintainer reviews the diff (the
   changelog, the bump, the certified matrix) and presses **Rebase and
   merge** once its CI and the `local-gate` status are green. Nothing else
   should land while the release pull request is open, and until the tag is
   pushed: `make release-tag` tags only the tree the run certified.

4. **Run `make release-tag`** from the same checkout, right after the merge.
   It tags `main`'s tip and pushes the tag, which fires the release workflow
   (below). It refuses, in this order, unless:

   - the record is `certified`, `landed` or `tip-certified` (a missing
     record, or a `pending` one, which is a run that never finished, is
     refused before anything touches the remote);
   - `main`'s tip tree is the record's tree (a rebase-merge changes the
     commits, never the tree, so another tree means something else landed)
     and its `pyproject.toml` carries the record's version.

   It does not wait for `main`'s CI on the merged commit. That tree is the
   one `make release` certified and the release pull
   request's CI and `local-gate` passed before the merge, and the tree check above refuses
   any other. Another run on `main` would test the same files again.

   The tag's name and message are `[tool.bumpversion]`'s `tag_name` and
   `tag_message` in `pyproject.toml`, and the message's last line names the
   run, the artifact and the commit of the measured conformance results.
   GitHub keeps that artifact for 90 days; if it is gone before the tag, run
   `make release` again (a [recertification](#release-recertification)). When an earlier run tagged and then
   failed to push, the local tag is pushed again if it names `main`'s tip
   with that message; a local tag of that name on anything else is refused,
   with `git tag -d` as the remedy.

(when-githubs-lanes-are-red)=

### When GitHub's lanes are red

The release names the job and the run. A lane counts when its step `Run the
lane` started. A job that never ran its tests (a lost download, no runner)
is *no result*, not green: the release prints the job and `rerun this job on
GitHub: <url>`, and goes on waiting for the next attempt inside the same
bound. Rerun that job on GitHub. While it waits, the release prints the
lanes that are still open. A lane that ran its tests and failed is red,
whatever a later rerun says: read the job, fix the cause through a pull
request, and start the release again (it starts a fresh run). The kernel
module coverage lane (`make kmodcov`) runs only on the release's side
until it has its row in `gate_scope.HOSTED_LANES` (#2471); from then on a
release requires it on both sides.

(release-recertification)=

**Recovery: the recertification run.** If something else landed between
`make release` and the merge, `main`'s tip tree is not the record's and
`make release-tag` refuses. The bump is already in `main`'s history,
untagged, so the release cannot simply be repeated. Branch from `main`'s tip
again (step 1, under another name such as `release/recert`) and run `make
release`: it sees that the remote has no tag for the current version and that
the census names that same version, and runs in **recertification mode**:
every validation stage as usual, the matrix certified and committed when
it changed, the changelog regenerated for the same version and committed
when it changed, and **no bump**. When the run committed nothing, there is
nothing to merge: it certifies `main`'s tip itself (`tip-certified`) and
prints `main's tip is certified; run: make release-tag`. When it committed,
the branch lands through its pull request as in step 2, and `make
release-tag` follows the merge. A census above the current version (a
breaking change landed between the bump and the merge) runs an ordinary
release that bumps again; a census below it is refused.

A [hotfix](contributing.md#hotfix) that leaves `main`'s CI red blocks the
release until its follow-up lands: `make release`'s pending record requires
green CI on the tip it starts from.

### The import-budget delta

`make budget-delta` measures the previous release tag and HEAD, file
operations per surface on every nox interpreter, and stops the release on
growth nothing approved. How it measures (pristine worktrees, the
confirming pairs, the caches) is in
[Contributing](contributing.md#the-import-budget); this section is what
the release needs from you.

**The approvals file** is `tests/unit/import_budget/approved_growth.json`,
committed like any source. For example, a file approving one growth:

```json
{"base": "v0.20.0", "entries": [
  {"surface": "run", "minor": "3.12", "buckets": {"site:yaml": 14}, "why": "run now reads YAML suites"}
]}
```

`base` is the release tag the entries were written against. Each entry
names a surface, optionally one minor (without it, the entry holds on
every minor), the buckets that may grow with the most each may grow by, and
a `why`. An entry approves a growth when every bucket that moved is named and
within its amount; an unnamed bucket may move only by the measurement's
noise. Entries are **in force** while `base` is the tag the delta measures
against; once a newer tag exists, every entry is **spent** and printed as a
`NOTE`, never used as evidence. Approvals expire at the tag: the file is not
emptied, but against the next tag its entries are spent `NOTE`s and approve
nothing, so prune them in the next approval you commit. An entry nothing grew for is a `NOTE` (unused),
never a stop. A `why` that is still the printed placeholder is refused.

**A stop** is judged over every minor first, then printed once: a `STOP:`
block with one line per surface that grew beyond its approval, the paths
that moved under it, and `to approve, write
tests/unit/import_budget/approved_growth.json:` followed by the complete
file (the entries the run used plus the ones the stops warrant). Replace each
new `why` and land the file through an approval pull request to `main`
(CI's `import-budget` judges it; an approvals-only commit is judged without
measuring, see [Contributing](contributing.md#the-import-budget)). Do not
commit it on the release branch: `release-preflight` refuses a branch that is
not `main`'s tip. Once it merges, cut a NEW release branch at the new `main`
tip and run `make release` again.

**A stop that is not growth:** `the generated project does not run at <tag>`.
The harness's generated project could not dispatch under the previous
release, so no project surface was judged. No approval lifts it: an
approvals file the `STOP:` block prints is for growth on other surfaces only. Make the project load on both sides
(its lab is `tests/_fixtures/budget_project_lab.json`; see
[Contributing](contributing.md#the-import-budget)), land that through a pull
request, and release from the new `main` tip. A single surface the previous
release cannot run for its own reason (a verb added since) is still a
`not measurable` line, not a stop. When `reports/budget/other/<minor>.json`
holds the other environment's records for that minor (CI's
`budget-<minor>` artifact, placed by hand), each grown surface's stop line is
followed by an `other environment:` line with that environment's numbers.
An approval applies to both environments, so when they measure a bucket
differently, approve the larger amount and say so in the `why`. The
`other` bucket is the usual case. It holds every path under no measured
root, and its machine-dependent part (the interpreter install, the loader's
shared libraries, locale and OpenSSL configuration) is laid out differently
on CI's x86_64 runner and the aarch64 dev VM, so the same tree can grow it
by an operation or two more on one of them. A pull request's approval is
written from CI's numbers alone, so the larger figure usually first shows
up as a release stop on the dev VM, with the `other environment:` line
beside it.

The same delta runs on every pull request whose diff can move the budget,
against the release tag nearest its merge base, so most growth is approved
in the pull request that causes it. A pull request measures the oldest and
the newest Python, and the others only when one of those fails or the
approvals file changes, so growth on one of the others alone can stay unseen
until this stage (see
[the CI job table](architecture/quality-gates.md#what-binds-each-gate)).

(landing-import-budget-context)=

### Landing the import-budget certificate

The `import-budget` job is a required context of `main`'s ruleset. When a
pull request adds or removes a required context, the maintainer edits the
`main` branch ruleset on GitHub (Settings → Rules → Rulesets), adding the
required status check (here `import-budget`), and updates
`.github/required_contexts.json` in the same step as the merge.
`tests/unit/test_landing_ruleset.py` pins the ruleset against that file, and
`make release-preflight` runs that pin, so a ruleset and a file that
disagree stop the next release at its first stage.

The `import-budget-delta` legs' `timeout-minutes` (in both of their jobs in
`.github/workflows/ci.yml`) is a placeholder until a leg has run: the first
measured leg's time sets it, in a follow-up change.

## What the tag push triggers

Pushing a `v*` tag fires [`.github/workflows/release.yml`](https://github.com/ludachrish3/otto-sh/blob/main/.github/workflows/release.yml):

- A **guard** job inspects the tag. Only final-version tags (`vX.Y.Z`)
  proceed to PyPI. Prerelease tags (`v0.4.0rc1`, `a2`, `b1`, `.dev0`) are
  skipped here — those are for the TestPyPI dry-run workflow instead. For a
  final tag it then fetches the tag and checks that it is an annotated tag
  of the commit the run checked out, and that this commit is on `main` (an
  ancestor of `origin/main`). It does not read `main`'s CI on that commit:
  `make release-tag` tags only the certified tree, which passed its local
  gate and its pull request's CI before the merge. A tag made by hand off
  `main` publishes nothing. Last, it fetches the
  measured conformance results the tag's message names, and requires them to
  be green, whole and of the commit GitHub tested for this release. From that
  commit to the tag, only what a release writes may have changed: the
  changelog, the version and the kernel module library's matrix. The docs
  show them as a table, and the release carries them as
  `conformance-results.json`. If **guard** fails, nothing was published:
  delete the tag (`git push origin :refs/tags/vX.Y.Z` and `git tag -d
  vX.Y.Z`), run the recertification, and tag again.
- **build** produces the sdist and wheel via `make wheel-check`: it builds
  the web frontends first (they ship inside the wheel for air-gapped labs),
  runs the air-gap/brand gates, then `uv build` plus embed assertions —
  including that the wheel carries the `py.typed` marker described in the
  {doc}`library docs <extend/python-library>`. The build backend itself refuses an asset-less wheel,
  so a bare `uv build` without the web step fails rather than publishing a
  frontend-less package. The build then goes through `make wheel-smoke`:
  the wheel is installed over otto's runtime dependencies alone (no dev
  group, nothing from `src/`), once at the locked versions (nox session
  `wheel_smoke`) and once with every direct dependency pinned to the minimum
  `pyproject.toml` declares, on Python 3.10 (`wheel_smoke_floors`). Each
  time, `scripts/wheel_smoke.py` checks that the installed otto is the
  built wheel, file for file against the wheel's `RECORD`, renders a
  template that imports the installed `otto.libsonnet` under the Jsonnet
  binding the host's marker installs, imports every module, runs every
  third-party import statement in otto's source (the function-local ones
  too), and runs `otto test`, with pytest's plugin autoload on and off.
  Every other lane runs an editable otto in the dev venv, where a
  development dependency can hide what an installed otto lacks; the import
  budget measures an editable otto too, in a runtime-only venv. CI's
  `wheel-smoke` job runs the same target on every push.

  When only `wheel_smoke_floors` is red, a minimum in `pyproject.toml` is
  lower than otto needs. Either the floors do not resolve (uv's error names
  the package whose minimum another one outgrows, or a minimum that is a
  yanked release), or the smoke fails on an import that names the package.
  Raise that minimum to the lowest version that passes, run `uv lock`,
  update the table in {doc}`dependencies`, and run `make wheel-smoke` again.
  Do not change the lock to fix it: the locked install was already green.
  If the failing package is not one `pyproject.toml` declares, a new release
  of a transitive dependency broke at the floors: this session resolves
  those fresh, where the locked one does not. Raise the direct minimum that
  lets the bad release in, or declare that package with a minimum of its
  own. The nightly `unit-floors` lane runs the unit suite at the same
  floors, and is triaged the same way.

  The nightly `packaging-offline` jobs, one for each platform, prove the
  {ref}`air-gapped install <air-gap-download>` on each platform its Step 1
  names and on every supported Python (nox session `packaging_offline`):
  Step 1's `uv pip compile` and `pip download` of the built wheel for that
  platform's target and tags, a
  fresh venv that installs it with no index, the same identity check and
  library render. Then the page's
  {ref}`project inside the gap <air-gap-create-project>`: a project whose
  `environments` is the cell's platform and whose `requires-python` is that
  one Python runs `uv add otto-sh` offline from the same directory, and its
  `.venv` gets the same check. The job's log ends with one line for each
  Python. A red cell whose download fails names the
  dependency that no longer ships a wheel for that platform and Python; a red
  `uv add` names the package the lock could not find; a red render names
  the binding. The platforms, their targets and tags are one table,
  `OFFLINE_CELLS` in `noxfile.py`. The Windows runner is no row: it runs
  Step 1 for the Linux x86-64 target, checks the built wheel's sha256, and
  runs `uv lock` on the page's project offline from the result, installing
  and rendering nothing (`STAGING_ONLY_HOSTS`).
- **publish** uploads to PyPI via OIDC, gated by the `pypi` GitHub
  Environment.
- **docs** builds the HTML documentation on a clean runner and packs the two
  tarballs that {doc}`installation` promises: `otto-docs-<version>.tar.gz`
  (live URLs) and `otto-docs-offline-<version>.tar.gz` (external documentation
  links rewritten to relative paths by
  `scripts/relativize_docs_links.py`, for readers inside an air gap). It runs
  in parallel with **build** and **publish**.
- **github-release** creates the GitHub Release, attaching the artifacts, the
  two docs tarballs, `conformance-results.json`, and release notes generated
  by git-cliff.

### If the docs job fails

`make release` builds the docs before it bumps the version, so a docs failure normally stops
the release locally and no tag is ever cut. A failure on the
runner therefore means an environment problem there (npm, apt, the Chromium
install, a network blip), not broken documentation.

**publish does not depend on docs, deliberately** — a hiccup packing a docs
tarball must not block the one irreversible step of the release. The measured
results are no reason to wait either: **guard** has judged them before anything
is published. The cost is that such a run publishes to PyPI without creating
the GitHub Release. Nothing is stuck; recover with whichever of these fits:

1. **Re-run the failed jobs** — `gh run rerun <run-id> --failed`, or the button
   in the Actions tab. The re-run targets the same tag, and **publish** is not
   re-run because it already succeeded, so PyPI is never uploaded to twice.
   When **docs** passes, **github-release** creates the release.
2. **Create the release by hand.** The tag already exists on GitHub, so this
   creates the missing release rather than editing anything. The run keeps the
   packages and the measured results as artifacts; the docs tarballs follow
   with the next step:

   ```bash
   gh run download <run-id> --name dist --dir dist
   gh run download <run-id> --name conformance-results
   gh release create vX.Y.Z --verify-tag --notes-file <notes> \
     dist/*.whl dist/*.tar.gz conformance-results.json
   ```

3. **Attach the tarballs to an existing release** — build them locally, at the
   tag, with the same commands the job runs, then upload. The docs show the
   measured results as a table, so that file is fetched first: from the release
   when it exists, since GitHub deletes a run's artifacts after a time, else from
   the run. `make docs` does not do here: it keeps pages that were built without
   the table. Everything goes into a fresh directory, and the parentheses with
   `set -e` stop at the first command that fails, so nothing half built is
   uploaded:

   ```bash
   (
     set -e
     V=X.Y.Z
     out="$(mktemp -d)"
     gh release download "v$V" --pattern conformance-results.json --dir "$out" ||
       uv run python -m scripts.conformance_results release --tag "v$V" --out "$out/conformance-results.json"
     make web
     OTTO_CONFORMANCE_RESULTS="$out/conformance-results.json" \
       uv run sphinx-build -E -a -W -b html docs/ "$out/html"
     uv run python scripts/relativize_docs_links.py "$out/html" "$out/offline"
     tar -C "$out" -czf "$out/otto-docs-$V.tar.gz" --transform 's,^html,otto,' html
     tar -C "$out" -czf "$out/otto-docs-offline-$V.tar.gz" --transform 's,^offline,otto,' offline
     gh release upload "v$V" "$out/otto-docs-$V.tar.gz" "$out/otto-docs-offline-$V.tar.gz"
   )
   ```

Never move a pushed tag to retry a release. If a tagged commit really does
carry broken documentation, ship the fix as the next patch version.

## TestPyPI dry-run

To rehearse a release without touching production PyPI, dispatch
[`release-testpypi.yml`](https://github.com/ludachrish3/otto-sh/blob/main/.github/workflows/release-testpypi.yml)
from the Actions tab (`workflow_dispatch`). It builds and uploads to TestPyPI
via the `testpypi` environment. Prerelease versions (e.g. `0.4.0rc1`) are the
natural fit for this path.

## Documentation publishing

The hosted documentation at
[otto-sh.readthedocs.io](https://otto-sh.readthedocs.io) is **not** built or
published by GitHub Actions. Read the Docs builds it independently off its own
webhook, using
[`.readthedocs.yaml`](https://github.com/ludachrish3/otto-sh/blob/main/.readthedocs.yaml)
(`sphinx-build -W`, so warnings fail the build).

Read the Docs builds both the tracked branch and the `v*` release tags, and
serves them under separate URLs:

| URL | Serves |
| --- | --- |
| `/en/latest/` | The tracked branch. The **default** — the bare `otto-sh.readthedocs.io` redirects here. |
| `/en/stable/` | The highest release tag by semantic-version ordering (not the most recently created tag). |
| `/en/v%OTTO_VERSION%/` | That specific tag, pinned. |

A documentation change reaches `/en/latest/` as soon as it lands on the tracked
branch, independent of cutting a PyPI release; it reaches `/en/stable/` only
when a release is tagged.

Because the default is `latest`, a reader arriving at the bare URL lands on
development docs having passed no version selector. Those builds therefore carry
a dismissible banner saying so and linking to `/en/stable/`, and their page title
gains a `+dev` marker (`otto %OTTO_VERSION%+dev documentation`). Both come from
[`scripts/docs_build_stamp.py`](https://github.com/ludachrish3/otto-sh/blob/main/scripts/docs_build_stamp.py),
which classifies the build from Read the Docs' environment variables, falling
back to `git describe`. Nothing here needs doing at release time — tagging is
what flips it.

The release-notes pages are rendered at build time from tagged git history, so
every docs build needs the full history and every tag: the `docs` jobs in
`ci.yml` and `release.yml` check out with `fetch-depth: 0`, Read the Docs
unshallows in a `post_checkout` job, and the renderer refuses a shallow
checkout rather than publish partial notes. Pushing the release tag is what adds
its page; `make docs` rebuilds when the set of tags changes.
