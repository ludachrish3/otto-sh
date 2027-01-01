# Expected results are committed, measured results are generated: design
Issue #2044. Replaces part of section 7.7 of the host-parts design. Fifth draft. "Today" is branch `one-route-items`.
**The aim.** One checklist of everything conformance owes. What otto should do for each entry is committed and reviewed. What a run
measured is generated and held to it in one step. Nobody commits a conformance measurement, and CI commits nothing. (The kernel
coverage table is measured on our own machines and stays a committed file.)

## 1. The expected file: `tests/conformance/expected.toml`
Everything works unless the file says otherwise. This is all of `identity-transfer`, with its 99 routes.

```toml
[[identity-transfer.known_failure]]
issue = 1823
says  = "through a login proxy, a transfer as root or as a user reached by switching is refused"
where = { leg = ["proxied"], transfer = ["nc", "scp", "sftp"] }
fails = ["elevated/*"]
[[identity-transfer.known_failure]]
issue = 1823
says  = "a user whose login the server refuses gets a su prompt instead of a denial"
where = { connection = ["telnet"], transfer = ["nc"] }
fails = ["refused/*/refused"]
[[identity-transfer.known_failure]]
issue = 2275
says  = "through a login proxy, a transfer that names no user runs as the account you connected as"
where = { leg = ["proxied", "chained"], transfer = ["scp", "sftp", "ftp"] }
fails = ["login/put/lands", "login/put/denied-*", "login/get/fetched", "login/get/denied"]
[[identity-transfer.known_failure]]
issue = 2283
says  = "where ftp has a credential of its own, a transfer that names no user runs as that account"
where = { leg = ["own-credential"] }
fails = ["login/put/lands", "login/put/denied-*", "login/get/fetched", "login/get/denied"]
[[identity-transfer.known_failure]]
issue = 2284
says  = "over ftp, a transfer that names any user is refused, without naming them"
where = { transfer = ["ftp"] }
fails = ["named/*", "elevated/*", "refused/*/refused"]
[[identity-transfer.known_failure]]
issue = 2306
says  = "inside as_user(), a transfer with a connection of its own moves every file as the login"
where = { transfer = ["scp", "sftp", "ftp"] }
fails = ["block/*"]
```
Checked by a script: these six entries give exactly the failing parts that today's functions give, on all 99 routes.
- **Part names:** most say only what is asked (`put`, `returned`). Where an item asks for several users, a part begins with a role: `login` (no user named), `named` (has a login of their own), `elevated` (reached by switching, and root),
  `refused` (the server refuses their login), `block` (inside `as_user()`).
  In `put-placement`, `root` is root, signed in as itself or reached by switching. Eight behaviours have account names in their parts today;
  landing 1 renames them. Here each host has one account per role; a second one would be `named-2`, so it cannot hide behind the first.
- **`where`** names values of the route's axes, `leg` (`proxied`, `chained`, `own-credential`) or `venue`. All must match. Every asked
  route is `where = {}`, written out; a missing `where` is an error. `transfer` compares the name
  without its login, `specimen` the machine without the host id.
- **Patterns:** in part names `*` is any text, `/` included. An entry whose `where` matches no route, or a pattern that matches no part on any of those routes, is an error.
  Patterns are expanded against the part names the item declares, before anything is compared. What a run reports is never matched
  with a pattern: a failure of another shape must not fit into `*`.
- **Several known failures on one route are their union.** Exactly those parts must fail. Two entries may not claim one part.
- **Order:** behaviours as in the list; then `expects`, `refuses`, `not_covered`, `known_failure`; then by issue. A test checks it.
- **Other fields.** `refuses`: `parts`, `class` (the kind of refusal, or `unclassified`) and `says`. `not_covered`: `says`. `expects`: it
  works, with an answer that differs by route (the step of a progress bar, the output a console can carry). In a known failure:
  `leaks` (places, and a regular expression for the text), `item = "control"`, and `hides`: parts that cannot be asked once it fails.
- `cannot` is a reserved word until a check exists that shows it on a device. No tool writes this file.

**The product no longer chooses its own expected answer, from landing 1.** These move to the file, and where the product
declares the fact, a test checks that it says the same: `host.capabilities` (options item, `sudo` and `user` helpers, the identity and frame contracts that use them),
`supports_mode`, the class test for recursive transfers and their control, the steps of a progress bar in both directions, the
console's `exact_output`, and which transfers sign in by themselves. The code allows it: each is fixed by the route before a host is
opened. The nine arms of the options item become named parts, so it needs no split. An arm without a stimulus becomes `not_covered`.
**Moved in landing 1:** the 25 `Defect` texts of the page and the issue constants of `_known_failure.py`. `says` is the one sentence.
**The hermetic runs and stand-ins** use the same file (nine behaviours have known failures there today).
An entry for one of them names its specimen or `venue = ["hermetic"]`. Those results are judged by pytest and stay off the page.
**What stays outside the file:**
- how a failure or refusal is recognised (error class, sentence, which account denied it): in the test;
- which parts an item has, and which routes are asked and drawn: each test module, until step 2 of the host-parts plan;
- the names of a route's shell and frame, read from the lab files through the product. If one changes, the old route is a loss;
- what the netcat contract expects: its table (`tests/conformance/_nc_rungs.py`) stays the one source, and the page is generated from it.
  Its checks are promised and leave records like every other item, as one behaviour, `netcat`, whose route is the name of the check.
  Two more axes (netcat, strategy) would have renamed every route of the suite. Paths and exit statuses stay facts of the machine.
  `test_bed_opener_witness.py` checks the test tools only.

## 2. Losses need a line, additions are listed
`scripts/check_conformance_losses.py --against <base>` builds list and file at the merge base and at the head, each from its own code,
and compares every route and part by name.
- **A loss:** it was there and is gone, no longer asked, drawn or measured (`hides`), or its promise is weaker or wider. A refusal is the
  same only with the same class; a known failure only with the same issue, item and channel and no more parts, places or hidden parts.
  A changed pattern for a leak, or a changed `expects`, cannot be compared, so it is a loss.
- **An addition:** a route of a behaviour, a machine or a profile that the base did not have. The summary lists it with its promise, those
  that do not work first. No line is needed. A new route of a behaviour AND a machine that the base had needs a line if it does not
  work, is not covered or is not drawn: nothing enlarged the list, so it is a gap that somebody has to explain.

Each behaviour that lost something has one line in a commit message of the pull request:

    Conformance-loss: <behaviour> <number of losses> <digest>: <why this is right>

- **The digest** is over the sorted losses of the behaviour in the whole landing: venue, whole route, part, channel, and what was promised
  before and after. No such route, a part that is not asked and a part that works are three states. So a line covers what its author
  saw and nothing else: it is stale as soon as the resulting losses change, and not because the base moved.
- **Order of the output:** under the line to write, every loss of that behaviour, then what is new. Only then the lines given and what is
  wrong with them. A missing, stale, repeated or unexplained line is an error.
- **The two lists** have the same venues and no route twice. Only what a comparison reads is asked of a record, so a landing may add to it.

- **It is asked for early:** `make check-breaking` runs in the pre-push hook, so before GitHub's bed is used. CI's `lint-python` runs it
  too, beside the shrinking-rules check (CI calls each script by itself).
- **The maintainer reads the summary** of that job: the same output.
- **It cannot see** a test that keeps its name and checks less, or whether anyone read the line.

## 3. Evidence, and the step that judges it
`scripts/conformance_results.py`: list + file + the records of one run and copy give one results file, one page, one exit code.
- **Complete:** each owed route has exactly one record, compared by whole route through `account()`; a second is an error.
- **Apart:** the failed parts of the body and the findings of the frame check. A control's body must pass; its frame result is held to
  its own entry. A part not asked after a failure is recorded as not measured, with the part it depends on, and must be in `hides`.
- **Refusals:** checked for every part that passes, also inside an item whose other parts fail as known: red if a promised refusal did
  not come, an unpromised one did, or its class is another (`unclassified` included).
- **When a known failure passes,** the step prints the entry and all routes and parts that pass now: one more run, not two.
- **Identity from outside:** run, commit, venue, half, copy, attempt. Per half the green attempt is taken whole; copies never mix. A
  sampled run, or one with a half missing, is never judged as a table.

**CI needs a new kind of job.** Today `hosted.py` puts every lane in one of two matrices, each job with a bed. Landing 2 adds a third
group (no bed, needs both halves) there and in `bed.yml`: `conformance-results (copy N)`, after both matrices. `gate_scope.py` lists it
as third part of `make conformance-bed` and as a hosted lane, and sends a change of the step to the bed. The halves upload their
records in a required step. The job checks for both before `Run the lane`: a half that never ran is missing, which a rerun may fill. A
red attempt stays red in a release. No local result counts for any of the three.

## 4. What is shown where
**`latest` shows the expected table** (the maintainer's choice, 2026-12-31), with known failures and what is not covered or not drawn. Each landing that reaches
the bed was held to it. A reader loses dates, which device was measured and what it said, and an error of `gate_scope` can go unseen until
the next bed landing or release. The page links the last release's measured table. A pull request's table is a file of its run (90 days).
**A release** gets the measured table with dates as a file, and inside both offline archives. Its hosted page links it, because Read the
Docs builds before the release has files. No extra run is needed: `release_record.py certify` already refuses a final commit that
differs from the tested one in more than the kernel table, changelog and version lines. New are only the run's id in the tag's
message, as the address, and one step in `release.yml`'s first job, before PyPI: fetch that file (`actions: read`), check that it is
complete and green, is from `bed.yml`, and that its commit is an ancestor of the tag. Dropping the id would mean searching for the run.

## 5. Order: two landings, after #2501
1. **The expected file and the loss check,** as in sections 1 and 2. A comparison shows that file and today's functions agree on every
   route and part. It is run once, before the functions are deleted in the same landing; its result goes on the pull request, and no test of it stays. **Trusted change:** `hosted.py` takes no local result for the halves and, named in advance,
   `make conformance-results`; `main`'s copy judges pull requests. The committed table, its judge and its page still work.
2. **All writers and readers of records together, and netcat:** records, step, CI job, pages, release. The committed table (16,707 lines),
   its accepted changes, the collation (1,050) and about 70 tests go. `MEASURED_ROWS` keeps the kernel table.
Agree the order with #2453 first (shared: `bed.yml`, `ci.yml`, `hosted.py`). **Plan 01:** Task 6 becomes section 3, Tasks 7 to 11 go.
## 6. Decided by the maintainer
- `latest` shows the expected table (2026-12-31).
- A release drops its local conformance run (2026-12-31: "Let's drop the local conformance gate during a release."). It goes in landing 2, in the
  same commit that makes GitHub's complete table the certificate: until then `release-matrix` is what fills the committed table. The
  target `make conformance-bed` stays for use by hand.
