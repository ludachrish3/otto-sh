# The import budget starts with two Python versions (#2125)

**Status:** approved by the owner on 2026-12-31.

## What and why

A pull request uses about 350 minutes of runner time whatever it changes, and the account has 40
runners. #2125 asks that a change runs only what it can affect. For the local gate that is done
(#2454), and the bed lanes are chosen that way too. This design looks at the rest of `ci.yml`.

It proposes one change, to the import budget, and says why the other candidates stay as they are.

## What was measured

The last 80 merged pull requests with their job times, and 181 failed runs of pull requests from
the last weeks with their logs. Jobs of Python 3.15, which no longer run, are left out.

The import budget compares how many file operations otto's commands need with the last release. It
does that on five Python versions, 46 minutes for an average pull request. It failed in 34 of the
runs:

| Runs | What it was | Seen on 3.10 or 3.14 |
|---|---|---|
| 30 | more file operations than the last release | all 30 |
| 2 | the measurement itself could not run, on every version | both |
| 2 | a failed download on the runner | no matter |

## The change

In a pull request the budget runs on **3.10 and 3.14** first, the oldest and the newest version.
3.11, 3.12 and 3.13 follow only

- when 3.10 or 3.14 fails, so that the author sees all five results in one run; or
- when the pull request edits the approvals file (`approved_growth.json`). An approval can name
  one version, and the release checks all five, so it is tried on each of them before it lands.

On `main`, a run that is not skipped (#2505) and needs the budget measures all five, as today. So
does every release. When a change needs the budget at all stays as it is.

## What it saves

Replayed on the 80 pull requests: 46 minutes become 21, which is 7% of an average pull request. The
replay leaves out the pull requests where 3.10 or 3.14 fails, which run all five as today.

It frees runners. One pull request alone hardly finishes sooner, because other jobs take longer.

## What can go wrong

Growth on 3.11, 3.12 or 3.13 alone is no longer seen in the pull request. In the runs looked at it
never happened. Most commands also have a fixed limit on every version in the unit tests, with
about 10% of room. What gets past both is found at the release, which compares all five versions:
later, without naming the pull request that caused it, and only if no other change has made up for
it since. The night does not look for it.

## How

- `ci.yml` gets a second budget job for the three versions in the middle. It waits for the first
  one. The versions are written in the two jobs, and a test holds them to `.python-versions`.
  Its condition starts with `!cancelled()`: without a status function GitHub skips a job after a
  failed one, and the author would not see the middle versions. It names everything else it needs:
  the admission and `budget-scope` succeeded, `tested_by` is empty, the budget is needed, and the
  first job failed or all versions are needed.
- The `budget-scope` job answers one more question: are all versions needed. That is so on every
  push and when the change adds, edits, renames or deletes the approvals file (`changed_paths`).
- The required check `import-budget` needs a successful admission and `budget-scope`, and is green
  for these results only:

  | Budget needed | All versions needed | First job | Second job |
  |---|---|---|---|
  | no | any | skipped | skipped |
  | yes | no | passed | skipped |
  | yes | yes | passed | passed |

  Today it accepts any skipped budget, so an empty answer would pass.

## What stays as it is, and why

- **When the budget runs.** It runs for nearly every pull request (79 of 80), also for a change to
  a script. A list of the files it depends on would save 5 more minutes, and a file missing from
  the list would go unnoticed until the release.
- **The repeat of changed test files** (44 minutes). Two cuts were tried on the data. Fewer
  Python versions: 4 of 7 failures that only the repeat on a newer version found would have been
  missed. Only the changed tests of a file: in 15 of 29 failed repeats, every test that failed was
  one that the pull request had not changed.
- **Unit tests on all versions when otto itself does not change.** Choosing the tests by what they
  import would save about 20 minutes, 5%, but tests also load files in ways that no import shows. A
  release would also need to know which runs were complete.
- **Tests by feature area, and docs-only changes**, the first draft on #2125. A product change
  nearly always touches a second area or a shared file, and then everything runs. None of the 80
  changed only docs. A change to tests and scripts alone still costs about 280 minutes.
- **Comment-only changes.** The reason was the 80-minute local gate, which is gone.

With this change #2125 is closed. The mapping in its first draft is withdrawn, not delivered.

## Tests

- The second job runs on a push, with a change to the approvals file (also its deletion), and when
  the first job failed; and not otherwise.
- The two jobs together hold every supported version, each once.
- The required check for each combination of results, a missing answer among them.
