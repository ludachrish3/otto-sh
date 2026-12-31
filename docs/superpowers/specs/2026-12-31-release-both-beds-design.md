# A release needs the lab tests green on both beds (#2402)

## Why

A release is tested on the lab VMs; pull requests are judged on GitHub's bed. Which lanes run, and what each runs, is decided once for both. The hosts are set up by the same scripts, but at other times. If the same tests pass on both beds for the release's commit, the beds agree in everything the tests look at.

Rulings by Chris, 2026-12-31: no test-by-test comparison, since both sides passing the full set is enough; nothing is taken from an earlier run or stamp, since a little more time is the safer direction; no separate check for drift.

This holds for the pytest lanes that both sides run. Each side also runs something of its own: GitHub checks every recorded docs capture, the release runs `console-release-bed`.

What both green sides leave unseen is a test of those lanes that skips on one bed because of the bed's state. One does: `test_a_hosts_systemd_cannot_load_the_module_the_guest_loads` runs on a runner and skips where the module guests start on demand (#2453), on purpose. The other skips follow from what a kind of host has, or from a listed gap in otto.

## 1. GitHub's side

Directly after `release_record.py pending` the release starts the `bed` workflow on its own branch, which is pushed and is `main`'s tip there, for every lane of `gate_scope.HOSTED_LANES`. GitHub's reply names the run (`return_run_details`); its id goes into the release record. A run whose `head_sha` is not the record's `trusted_head` is refused.

The kernel module coverage lane (`make kmodcov`) runs only on the release's side today, because GitHub's bed cannot run it yet. #2471 brings it there. With its row in `HOSTED_LANES` a release then requires it on both sides, and nothing here has to change.

It runs beside the release's own lanes. After `release-campaign` and before the version is written, a stage waits for the run's completion (the event), with an upper bound, and judges it. Before each long stage the same judgement is made once without waiting, so that a red lane does not cost the remaining stages.

**The judgement.** It reads the lane jobs of every attempt of the run (`filter=all`; the reader in `local_gate_status.py` asks for the latest attempt only). An attempt counts for a lane when its step `Run the lane` started:

| A lane's counted attempts | Meaning |
|---|---|
| one is red (anything but success at the job's end), whatever another attempt says | red: the release stops and names the job and the run |
| at least one, all of them green | green |
| none, and the run is not finished, or one is still running | pending: the final stage waits, an earlier check goes on |
| none, and the run is finished (a lost download, no runner) | no result: the stage prints the job, the run and "rerun this job on GitHub", and waits for the next attempt inside the same bound |

So a rerun fills a gap and never replaces a red lane.

**The same code.** GitHub tests `trusted_head`. At the final judgement HEAD must be that commit, or differ from it in nothing but the two files the matrix stages commit (`schemas/support_matrix.json`, `schemas/kmodcov_matrix.json`).

## 2. The release's own side

The release always runs `make coverage`, and the coverage stamp goes: `scripts/coverage_stamp.py`, its tests, its calls in `make coverage`, `make coverage-python` and `make release`, and the text about it. What ties the release's tests to a commit is the commit itself: HEAD and a checkout without uncommitted changes, looked at when the release starts, before each long stage and again at the final judgement (above).

`release-preflight` therefore refuses, before anything runs, what only the stamp refused until now:

- a changed tracked file, staged or not, or an ignored Python source under a test root (`dirt_refusals`, shared with `make gate-tip`);
- a virtual environment on another Python than the primary one;
- a variable on the `make` command line other than `BUMP`, `NEW_VERSION` and those the stamp allowed besides: `COVERAGE_THRESHOLD=50` would weaken a gate. The list of such variables is computed once in the Makefile; `make gate-tip` reads it too, so it stays, under a name without the stamp.

The stamp also noticed three changes in the middle of a run: other web assets, another patch release of Python in the virtual environment, and a `make coverage` that ran with another gate than the release declared. The release does not look for these any more. It builds the assets itself from a clean state, the checkout's own check covers their sources and the Makefile, and nothing in the release changes the environment.

**Certification holds the code to the judgement.** The judged HEAD goes into the release record. `release_record.py certify` refuses a record without it, and a HEAD that differs from it in more than the changelog and the files of the version bump. `make -n release` is refused, because make would run the recipe's own commands for real.

An ambient `PYTEST_ADDOPTS` is cleared for the whole release, as `make coverage` does for itself: `make stability` reads it today, so an exported `--deselect` would leave a test out unseen.

One earlier result stays: the release starts only from a commit whose CI on `main` is green, and does not repeat the hostless stages that CI ran on it (`release_stages.EVIDENCE`). The row of `coverage-ts`, which named the stamp, goes: the release runs it.

## 3. The merge rules, every night

A nightly job runs `tests/unit/test_landing_ruleset.py` with `OTTO_RULESET_CHECK=1` and the workflow's read-only token; `report-failure` waits for it like for the others. Measured on GitHub on 2026-12-31: that token reads the rules, their conditions and their enforcement; the answer leaves out `bypass_actors` and the repository's merge buttons (`allow_squash_merge` and its siblings). Those two tests are deselected there and stay with `make release-preflight`; a test added later is in the nightly by itself. That `main` takes rebase merges only is a rule too, so the nightly reads it.

## Tests

The judgement is a pure function over the attempts of a run; unit tests give it each row, a red lane rerun green, a green lane rerun red, a rerun of failed jobs only and a lane that is missing from the run. The GitHub side is driven through the injected `gh` runner of `release_record.py`. One trial before the pull request starts a real run from the branch and judges it.
