# A draft pull request's hostless CI runs before its local gate (#1733)

## Why

A landing's CI cannot start until its local gate is done. The pre-push hook
refuses a tip whose lanes are not stamped, and CI's `gate-admission` job holds
every validation job until the `local-gate` status for the head is posted. So
the hostless run (about 30 minutes) starts only after the local tip gate
(about 45 minutes on the shared bed, more when the lab queue is long). The two
run one after the other although neither needs the other's result.

The owner approved the change on 2026-12-06: a **draft** pull request gets its
hostless CI jobs before its author has a local gate, so CI and the gate run in
parallel. What it takes to merge does not change.

## Goals

- On a draft pull request from a branch of this repository, the lanes start
  at once, with no `local-gate` status on the head.
- No required context turns green on a head without a matching `local-gate`
  status, draft or not. That holds for `gate-admission` and also for every
  hostless context: a lane passing on a draft satisfies no required check.
- Marking the pull request ready re-runs nothing. The draft run's lane
  results stand.
- The pre-push hook lets a draft's branch through without stamps only on an
  explicit opt-in, and its refusal names that opt-in. With no opt-in it
  refuses exactly as today.

## Non-goals

- Changing what merges. `required_contexts.json` and the ruleset are
  untouched: the same names, still required, and nothing posts `local-gate`
  but the local gate (and the Dependabot stamp, unchanged).
- Checking in the hook that the branch's pull request really is a draft. The
  hook cannot always know (the first push has no pull request yet), and it
  does not need to: CI decides from the pull request itself. On a ready pull
  request's branch the opt-in buys what `--no-verify` buys today: a run whose
  lanes wait for the gate.
- Re-running CI on `ready_for_review` or `converted_to_draft`. A pull request
  converted to a draft after its run gets the draft path on its next push. A
  re-run reuses its run's event payload, so a re-run of a draft's run still
  admits its lanes after the pull request is marked ready; that is safe,
  since the certificates still need `gate-admission`.

## Design

### Two admission jobs

Today one job, `gate-admission`, is both the required context that verifies
the `local-gate` status and the job every validation job `needs:`. Those two
roles now part.

- **`gate-admission`** (required, name unchanged) verifies the status on every
  non-Dependabot pull request, draft or not, with the same `await` against
  the same expected description, and waits the same five minutes on every
  pull request: its draft-ness changes nothing about it. No lane needs it: its dependents are the
  certificates (below) and the failure report. So re-running it re-runs the
  certificates, never a lane.
- **`ci-admission`** (new, not required) is what every lane `needs:`. It
  admits at once a push to `main`, a Dependabot pull request, and a draft
  pull request from a branch of this repository. On any other pull request
  it waits for the status with today's steps and 8-minute limit, so a ready
  pull request's lanes, and a fork's, never start ungated.

The draft test, `github.event.pull_request.draft &&
github.event.pull_request.head.repo.full_name == github.repository`, appears
once, in `ci-admission`'s `AWAIT_LOCAL_GATE`. Forks are excluded: today a fork
gets no CI until the maintainer gates it, and the draft path must not change
that.

### The certificates

Every required context that a `ci.yml` job produces is now a certificate
that needs `gate-admission` and `ci-admission`. Each runs under
`if: always()`, because GitHub counts a skipped required check as passing,
and fails unless both admissions succeeded.

- The hostless certificates (`tests_hostless-3.10` … `3.14`) and
  `import-budget` already were certificates. They gain `gate-admission` in
  their needs and in their test.
- The other required lanes are `dashboard` (three browsers), `check-ts`,
  `lint-python`, `typecheck-python`, `docs`, `wheel-smoke`,
  `api-dump-invariance` (five Pythons) and `uv-floor`. Each now runs under a
  `-lane` name (`docs-lane`, `dashboard-e2e-lane (chromium)`). Its required
  name is a row of one matrix job, `lane-certificate`, whose `needs:` lists
  both admissions and those lanes. The row's step reads `toJSON(needs)` with
  `jq` and passes only if both admissions and its own lane succeeded.

The cost: a `needs:` names whole jobs, so each certificate row waits for
every required lane, and a matrix lane's rows share its one result (a red
browser turns all three dashboard contexts red, and the lane's own check
names the browser). Merging needs every one of them, so nothing that merges
changes.

On a draft, the lanes run at once, and the certificates wait for
`gate-admission`. It waits five minutes, like on any pull request, so on a
draft it usually fails first and the certificates go red. Each certificate's
first step then writes an annotation (the workflow's `GATE_UNMET`) saying that
the red waits only for the gate and that each lane's own check (a `-lane` job or a
hostless leg) shows the lane's result. Once a green `make gate-tip` posts the status on the pushed
head, `make gate-status` re-runs `gate-admission`, which re-runs the
certificates and no lane.

**Revised 2026-12-07.** The first version waited up to 100 polls a minute
apart on a draft, within a 110-minute limit, so that a gate landing in time
would turn the checks green with nothing re-run. In the first week the lab
queue ran about a dozen gates deep, so a 45-minute gate almost never landed
inside the wait. The wait went red anyway and held one runner idle per open
draft. The re-run it was meant to save costs a minute. The note on the
certificates is what makes the red readable instead.

### `make gate-status` reads both admissions

`admit_pr_run` waits for both admission jobs the run has (a run made before
this change has `gate-admission` alone) to finish.

- Both passed: nothing to re-run.
- `ci-admission` passed and `gate-admission` failed (a draft pushed before
  its gate): it re-runs the `gate-admission` job alone
  (`gh run rerun --job <id>`), which re-runs the certificates and no lane.
- Otherwise, `gh run rerun <run> --failed` runs as today. That covers a ready
  pull request pushed without its gate, an old run, and the race where the
  status lands between the two admissions' last polls, so `gate-admission`
  passes while `ci-admission` refused. The lanes `ci-admission` skipped run
  again with it.

GitHub re-runs jobs only in a finished run. If a draft's lanes are still
running, `gh` refuses and `make gate-status` exits 1 with `gh`'s words. Run
it again once the lanes finish.

### The pre-push hook's opt-in

`GATE_DRAFT_PUSH=1 git push` lets the hook pass branch tips whose lanes are
not stamped. `scripts/gate_tip.py --pre-push` reads the variable, and only
`1` counts, so the hook's `exec` line is unchanged. Everything else the hook
does still runs:

- a push to `main` is refused before any fetch;
- the plan is taken over the fetched `main`;
- a dirty tree is refused;
- the history check (`make check-breaking`) runs for the checked-out branch.

For each ref it lets through unstamped, the hook prints one note naming the
lanes still owed. `make gate-status` never reads the variable: posting
`local-gate` still needs every stamp. The refusal without the opt-in gains
one line after the `--no-verify` line:

```text
a draft pull request's branch may push before its gate: GATE_DRAFT_PUSH=1 git push (CI runs its hostless jobs; gate-admission stays unmet until make gate-tip, then make gate-status)
```

### `make land-draft`

`make land` gates first, then pushes. `make land-draft` runs in the order
that lets the two overlap:

1. Refuse when the branch's pull request is already ready for review. CI
   would hold its lanes until the gate, so `make land` is the right tool.
2. Push with `GATE_DRAFT_PUSH=1`.
3. Open the draft pull request (an existing draft is left alone).
4. Run `make gate-tip`, then `make gate-status`.

The author marks the pull request ready (`gh pr ready`) once
`gate-admission` and the checks are green.

## Testing

- `tests/unit/test_ci_gate_admission.py`:
  - both admissions' expressions, and the draft test spelt once and only in
    `ci-admission`'s, the fork clause included;
  - both admissions run the same default wait, and it fits their timeout;
  - every lane needs `ci-admission`, and only the certificates and the
    failure report need `gate-admission`;
  - every required context a job produces comes from a certificate of the
    gate;
  - the lane certificate's rows are its lanes' names less `-lane`, and its
    step tests both admissions;
  - the hostless and budget certificates test both admissions;
  - every certificate's first step is the note naming an unmet
    `gate-admission`, which only echoes, and its verdict step keeps the
    default condition.
- The other workflow guards that name the admission job follow the change:
  `test_changed_repeat_lanes.py` and `test_ci_playwright_container.py`.
- `tests/unit/scripts/test_local_gate_status.py`: `admit_pr_run` re-runs
  `gate-admission` alone when `ci-admission` passed; it re-runs every failed
  job when `ci-admission` failed, whether `gate-admission` failed or passed;
  it re-runs nothing when both passed, after waiting for both; and it names
  `gh`'s refusal of a re-run while the lanes still run.
- `tests/unit/scripts/test_gate_tip.py`: an unstamped tip pushed with the
  opt-in passes, prints the lanes it owes and still runs the history check.
  `main` and a dirty tree are still refused. Only `1` is the opt-in. The
  refusal names the opt-in.
- `tests/unit/test_make_static_targets.py`: `land-draft`'s recipe, in order.

## Documentation

- CONTRIBUTING.md: a short note under the TL;DR.
- docs/contributing.md: the flow in "Gating a branch before it lands", and a
  new subsection, "CI beside the gate".
- docs/architecture/quality-gates.md: the certificates row, and "CI admits
  the pull request on that status".
- AGENTS.md: the hand-back line.
