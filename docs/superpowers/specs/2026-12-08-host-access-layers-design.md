# One place for each decision about how a command or a file reaches a host, and as whom (#1800) — design

Revision 14, 2026-12-08. Approved by Chris on 2026-12-08. Revisions 4, 5 and 6 were reviewed by
Astra and by Fable, and revision 7 applied their corrections. Revisions 8
and 9 applied what Chris said on 2026-12-08 about `login --user`, about
every access to a host, and about getting in and being the user as two
layers. Revision 10 answers his question of the same day, whether this is a
clean layered design: Astra and I each reviewed revision 9 as an
architecture, both answered "partly", and this revision applies both
reviews. It adds "The layers", rewrites the guarantee so that it follows
from them, decides the seams before landing 4, and restates landings 4 to 8
as steps toward the layers. Astra checked those sections of revision 10.
Revision 11 applies what it found, and what Chris ruled the same day: a call
is supported or it is refused; otto gets in as the user themselves where it
can; and every other host verb must get all of this without knowing it.
Fable then checked the same sections of revision 10, and revision 12
applies what it found. Revision 13 applies two more points of Chris's from
that evening: conformance for the other host verbs is a later wave of 0.23,
and ftp's job ends when the bytes are carried. Astra and Fable each checked revision 12, and revision 13 applied both
checks. Both then read revision 13's edits. Fable judged the layers, parts 1
to 6 and rulings 1 to 6 ready for Chris; Astra asked for a set of small
corrections first. Revision 14 applies those and Fable's, in the reviewers'
own wording, and they have not been read again. Chris's rulings of that
night are written in place: no fallback after a refused login, for root as
for anyone; ftp paths are the host's; up to 200 local file operations.
He then approved the document as it stood, the four points of ruling 2 that
were still proposals included. "What Chris ruled" lists the rulings and what
is still his to rule on later, with evidence.

Revision 15, 2026-12-09, adds two things Chris asked for that day, and
nothing else. First, a contract that otto's command frame never reaches a
person: a user with a proxied login saw the frame's start and end lines on
the console and in `console.log` and `verbose.log`. Second, an application
shell on every kind of session and every kind of host, containers included,
which makes container cells part of the suite now. Third, proxy users
declared in the lab, so a proxied identity is checked rather than hoped
for. They are written in "Two contracts on every session", in the landings
that carry them, and in "What Chris ruled". The leak is #1888, and Chris
ruled it is fixed before the rest of this conformance work. Astra reviews
this revision; no other review for now.

Revision 16, 2026-12-10, adds one thing Chris asked for that day: `~` in a
transfer's path means a home, the remote end's on a remote host and the
local user's on the local side, on every transfer backend, ftp included.
It is written in part 4 ("Paths"), in landings 1 and 2, and in "What Chris
ruled". Astra reviewed it on 2026-12-10, and its seven findings are
applied, and a second pass's three: a working escape for a file named `~`, the order against
`default_dest_dir`, a positive identity and the right view for the
lookup, ftp through its stage, the missing checks, `account()` reused
rather than restated, the local `~` set apart from `$HOME`'s, and
containers in part 1's user order, staged, and checked in landing 8.

Revision 17, 2026-12-11, records what building the frame contract found,
and changes no goal. The work "in its own pull request ahead of the rest of
landing 2" is two pull requests: the first carries the instrument, the four
frame contracts (a command's value and the three sinks, a named session,
each way in, an application shell), the lab's proxy user and the
proxied-login leg; the second carries the `login` terminal capture and the
container cells. On its first full bed runs the contract found a second
leak of the kind #1888 was: a handshake answered late left its answer on
the line, and a proxied login logged it, READY marker included, about once
in two runs of the lane (#1984). It is fixed in the first pull request,
because the contract cannot land red some of the time. Two more of the
class were found by reading and are filed, not fixed: a traced shell
(#1986) and the Zephyr shell's rejection tail (#1987). The calls made on
the way are listed under "Calls I made", not yet approved. No review of
this revision beyond the pull request's own.

Revision 18, 2026-12-12, adds what a sweep of the open issues found, at
Chris's request that day. Every open issue of the previous three weeks
about a command or a transfer was read against the code and against this
document: none was fixed, eleven pull requests already open close about
thirty of them, and about thirty-five had no contract and no landing. The
ones that are about what a command returns, how a failure is told, and
what a path means group into three more contracts, written in "Three more
contracts, from the open issues"; two existing subjects (a session's life,
every verb on every host) take in the rest. Each contract lands before
its fixes, with every reproduced break a strict expected failure naming
its issue. Chris ruled the closures and #1944 the same day (ruling 12);
the three contracts and where they land are not yet approved. Goals 12 to
14 are new. Reviewed once by Astra and once by Fable, and rewritten from
both: the contracts are arms of the contracts that exist, a rare or
unreproduced failure is watched or claimed rather than marked, and the
container cells are on a remote parent only.

File and line citations are as the code stood on 2026-12-08, just before
0.22.0, and they drift from there.

This document decides the first three landings (the identity record and
page, the identity contract on the bed, the sessions record and page) and the
aim and test of the fourth. Each later landing opens with its own addition,
reviewed and approved.

## Intent

A user runs a command, moves a file or opens a terminal on a host, with
`run`, `exec`, a named session, an application shell, `put`, `get` or
`login`; over ssh, telnet, a console, a local shell or a container; as the
login user or as a user they name. They
should be able to pass the same options on all of them and get the same
result, or a refusal that names what cannot be done and why. Today that
depends on which path the call takes, and each path answers the same
questions for itself.

Chris's words (2026-12-07): the work "is all very patchwork and not
cohesive"; "as simple and elegant of a layering of responsibilities between
all the different protocols and terminals"; ssh, telnet and console "should
all support similar or the same options", on unix hosts and containers;
application shells on every terminal type are "another key gap"; the missing
layer was "terminal being true or false"; "it's okay for there to be gaps
potentially, but we need to identify what is supported, what is not
supported, and what we do plan to support"; "documentation and making this
more visible is one of the first steps"; "we are making the same decision 5
to 8 times. We need to make them one time in one place for each type."

On identity: "login proxies and user escalation are other facets that are in
dire need of conformance testing ... gap after gap with an inability to
specify a user or to either get files or run commands through a proxied user
or via escalation. These have become blockers at times and have needed
onesie-twosie fixes instead of a more cohesive design that ensures the
ability to be a specified user."

On 2026-12-08: "I do need the login verb to support the -- user option. Any
valid user can be logged in as via the login verb"; "I do want to ensure
that basically all host accesses for file transfers, for commands, for
logins respect these options. I did not mean for my list to be fully
inclusive"; and, of transfers that carry their bytes by commands, "things
like netcat or Shell file transfer methods need a sane command issuing
interface that respects all of the options that we are intending to
preserve ... that file should end up with the correct permissions and
ownership of that proxy user, not of whatever user was logged in."

And on getting in against being the user: "If the file transfer protocol
can only be logged in as a different user, we still want to allow that file
transfer, and then we just fix up the file on the remote end or the local
end to make sure that the ownership and permissions are the end result that
we expect ... That is a separate layer of identity. I think that they can be
the same, but they are not necessarily the same. And decoupling those things
possibly helps simplify the design"; "a valid user should be used to get to
the host, and then the end effects are applied to ensure that whatever is
trying to be achieved, like logging in, like a file transfer, whatever it
is, has the effects as if it was done as that user."

And on the shape of the whole (2026-12-08): "Does this meet a clean, layered
approach that has some kind of identified transport mechanism? And then
built on top of that, what else is trying to be done, whether that is
issuing a command, transferring a file, or logging in"; "I want it to be
elegant and evolve gracefully, as opposed to continuing to turn into lots of
patches"; "it looks as if any file transfer command or login is done as that
user, and the layering helps enable that appearance, even though that may
not be literally what happens"; "as if they have everything configured and
they have the correct credentials, it just works exactly as they specified";
"I'm not worried at all about remote file operations. I am worried about
just the startup cost and Python file operations."

On what is supported, the order of means and the test of the whole
(2026-12-08): "I don't want to get into any kind of exceptions at this
point. I want consistency and clear communication of what is supported ...
I'd rather support things or not. I think that mostly getting there and then
having it have a different user's ownership really defeats the purpose of
this exercise"; "If a user does have direct credentials, I would rather
directly log in as that user for these operations. I don't want to have a
generic user that is used at baseline and then always alter that identity
after access ... but I agree that having a generic fallback user that
enables additional logins and actions is needed"; "whether all of the
current host verbs and methods are enabled without needing to know all of
this extra machinery, if they get all of these attributes for free. That
means that we have achieved our goal."

And that evening: "planning for the conformance for all of those additional
verbs is definitely a goal, but that can be a later wave of work to make
that happen later in 0.23"; and of ftp, "as long as the FTP protocol
mentions valid user accounts and we can transfer as FTP, that is its job.
And then the terminal protocol would take over and ensure that there's the
correct file ownership with the OS accounts."

## Words

- **The bed.** The lab of virtual machines and devices the bed lanes run
  against.
- **Cell.** One entry of the conformance suite's matrix: a host on the bed
  (or a stand-in for one), a term and a transfer backend, with the facts the
  suite read from its lab entry. **Leg:** a variant of a cell built from the
  same entry, as the leg with a session setup hook is today.
- **Stand-in.** A local substitute the hermetic conformance suite uses where
  it has no real thing: a script that answers as `sudo` or `id` would.
- **Userland.** The tools a host has (`base64`, `timeout`, which `sudo`),
  which otto probes before it relies on them.
- **Scenario.** One host as configured: a family, a term, its users and how
  each is reached, and its conditions. Built from explicit data, no lab file.
- **Condition.** A named fact about a configuration that changes an answer:
  a proxied login, a session setup hook, a single-client line, a credential
  scoped to one protocol, a container's parent.
- **World fact.** A fact about the host that otto does not configure and can
  only find out: whether `sudo` asks for a password, whether root may log
  in, who owns a file. A scenario states its world facts beside its data.
- **Call.** One verb with one combination of options.
- **Kind of user.** The login; a user with a credential of their own; a user
  whose credential declares a proxy chain; a user with no credential; root.
- **Means.** One way of being a user: logging in as them; replaying the
  proxy chain their credential declares; a switch typed into a session;
  through root, by elevation; a container's `-u`. Part 2 of the guarantee
  gives their order.
- **Access account.** The account a connection or a transfer's protocol
  logs in as to reach the host. It is often the user the work is for, and
  need not be.
- **Behaviour record.** The committed file holding, for every scenario and
  call, what today's code does.
- **Route.** One open byte path to a shell or an interactive program, opened
  as an access account. (`otto.host.transport` already names the hop below a
  connection.)
- **File client.** A protocol's own way of moving files, opened as an access
  account: sftp, scp, ftp, `docker cp`, a local copy.
- **Realm.** The set of accounts a name belongs to: a host's unix accounts,
  a container's, an ftp server's own table. One name in two realms is two
  accounts.
- **Carriage.** Moving a transfer's bytes between otto and the host.
  **Placement.** Putting them in their place on the host: overwrite, links,
  owner, mode, directories, denial, cleanup. **Stage.** A private directory
  on the host that a `put`'s carriage ends at when it may not write the
  destination itself, and that a `get`'s carriage starts from when it may
  not read the source itself.

Earlier designs this one builds on, all under `docs/superpowers/specs/`:
`2026-11-13-command-execution-conformance-design.md`,
`2026-11-20-exec-as-short-lived-run-design.md` (landed),
`2026-11-19-container-cells-design.md` (paused),
`2026-11-19-container-identity-design.md` (backlog, with open choices).

## Why

Read from `main` on 2026-12-07. Nothing below was measured on a device.

**Identity.**

- The verbs reach one user by different paths. Take a user U who is not the
  login and has a credential of their own that ssh accepts, on an ssh host
  whose own login is not proxied, with the built-in `su` as it is shipped:
  `run(user=U)` types `su - U` into the session (`host.py:2737-2761`);
  `exec(user=U)` opens U's own ssh connection (`session.py:7590-7599`);
  `put` and `get` over scp or sftp authenticate as U
  (`unix_host.py:661-669`); `login --user U` raises
  (`unix_host.py:897-907`). A different mechanism per verb is not the fault:
  `run` keeps a session, sftp authenticates a subsystem, `login` hands a
  person a terminal. The fault is where the outcome differs (one verb is U
  and another refuses, or is someone else), and where two sites decide one
  question two ways.
- One question is decided at several sites. Whether a credential counts as a
  direct login fixes the protocol to ssh in some places
  (`connections.py:1101-1104`, `1115`) and reads the term in others
  (`connections.py:841`, `867`; `login_proxy.py:848`). #1790 is one result.
- A credential's proxy chain is replayed by sessions
  (`session.py:7636-7652`) and not consulted by an elevated transfer, which
  reaches the user through root (`elevated_transfer.py:366-380`).
- On a host whose login is proxied, with no user named and one set of
  credentials serving every protocol, scp, sftp and ftp move files as the
  account the login goes through, and nc as the login itself
  (`tests/integration/host/test_proxy_user_stability_integration.py:260-299`).
  Each protocol picks its own credential, so other configurations differ.
- A container's `get(user=)` accepts the user and copies with the daemon's
  permissions (`docker_host.py:1651-1676`). The local host refuses `user=`
  on `put` and `get`.
- The declarations disagree with the code: unix `put_user` and `get_user`
  are declared `chown`, whose meaning says the user's credentials are never
  needed (`capability_grid.py:59-65`), and a user with a credential is
  authenticated.
- 16 of the 28 commits to `privilege.py` since 2026-09-01 are fixes, and all
  3 to the elevated transfer (counted from `git log` on 2026-12-07 by commit
  type). 26 identity issues were open on the tracker that day: #380, #432,
  #444, #609, #736, #792, #935, #1086, #1259, #1328, #1388, #1407, #1659,
  #1696, #1706, #1710, #1775, #1776, #1778, #1779, #1781, #1782, #1783,
  #1785, #1788, #1790.
- The conformance suite tests little of it. No cell has a proxied login
  (`tests/unit/test_conformance_entry.py:148-150`). On the bed its second
  user is always one with a plain credential of their own
  (`tests/conformance/_entry.py:340-360`); off the bed it is a stand-in. It
  holds "no bed `sudo` asks for
  a password" and "the second user may not run `sudo`" as two constants for
  the whole bed, which no longer match the guests (#1807), so those arms run
  against a stand-in. The transfer contract asserts nothing about `user=`.
  The integration suite does run a password-asking `sudo` and a proxied
  login, each from credentials written into the test.

**Sessions and terminals.** The counts are on #1800, with the working that
produced them.

- Since 2026-09-01, 269 of 1,351 commits touched `src/otto/host`. In
  `session.py` 45 of 81 commits are fixes.
- Whether a verb gets a terminal is decided in eight or more places. "Is
  this line single-client" is decided in four, and they disagree (#1802).
- Of about 58 refused combinations, 8 are declared. The rest are strings at
  the place they are raised, as four error types.
- No conformance cell is a container, none drives an application shell or a
  named session, and `terminal` is not an axis of a cell.
- A user whose login is proxied saw otto's command frame, its start and end
  lines, on the console and in `console.log` and `verbose.log` (reported to
  Chris, 2026-12-09; the cause is not yet found). The suite checks for the
  frame in two places only: a call's value (`framing_leak`,
  `tests/conformance/_framing.py:48`), and, in the log contract, the records
  that carry a command's output lines, compared with that value
  (`tests/conformance/test_log_contract.py`). No check reads every record
  otto writes, or the console, for the frame. On the bed, no host's own
  login is proxied: the proxied credential in the suite is the stand-in user
  a switch reaches (`tests/conformance/_cells.py:164-184`).
- Application shells are tested by e2e tests, not conformance cells: on
  the local host, on a host and on borrowed handles
  (`tests/e2e/host/test_app_shell_e2e.py`); on one guest's `mysql` through a
  proxy; and in containers on the one parent the docker tests lease, with a
  root-default and an app-default image and a borrowed handle
  (`tests/e2e/docker/test_docker_identity_e2e.py:259-289`). Not on telnet, a
  console, a proxied login or a second container parent.

## Goals

1. A user named on any verb is that user for the work, by the guarantee
   below, reached by one planner and one executor. This comes first.
2. A committed record and a published page of what today's code does for the
   scenarios and calls this document lists: refused, and why; or which
   connection and session it takes, in which terminal mode, as which user and
   by which means.
3. Every refused row is classed.
4. Each decision is made in one place, with the record's outcomes as the
   check that nothing changed.
5. After that, every change of behaviour is a reviewed difference in the
   record.
6. The four layers under "The layers": one session core over any byte path,
   one way of becoming a user above it, and operations that never choose an
   account, a credential or a session.
7. A custom host class and a custom term backend get rows and conformance,
   as shipped ones do. Not in the first landings; see "A project's own
   classes".
8. Less code. Every landing names what it deletes and what it adds.
9. Every host verb and method gets the guarantee from the operations it is
   built on, and knows nothing of how the user was reached. This is Chris's
   test of the whole design. A verb that is not built on them is named, with
   its reason. Its conformance is a later wave of 0.23 (landing 9).
10. otto's command frame never reaches a person: not in a value, not on the
    console, not in any log file otto writes at INFO or above. On every
    route, terminal mode, way of getting in and kind of host. See "Two
    contracts on every session".
11. An application shell works on every kind of session and host: ssh with
    and without a terminal, telnet, a console, the local host, a container,
    a proxied login, a borrowed handle and an `as_user()` block. Where it
    cannot work, the refusal is declared and on the page.
12. A command's answer is its own. Its value is the command's output, once
    and exact, with nothing of otto's and nothing of an earlier command in
    it (whether text the user asked the shell for, a trace or sudo's
    prompt, is part of it is ruled case by case);
    its exit code is the command's; and each answer belongs to the call
    that asked, an `expects` pattern included. On every route and terminal
    mode. This widens goal 10 from otto's frame to everything that is not
    the command's.
13. A failure says what failed. A command that ran and failed, one that
    timed out, a connection that was lost, a credential or a means that
    was refused, and a thing that is absent are different answers, and
    each is the same answer on every route, for `run`, `exec`, the file
    verbs and a container's `exec`. Transfers, `login` and application
    shells are not in it yet.
14. A path means the same on every transfer. A relative path, `~/`, a
    name with a space, two sources with one name and a named user give
    one result on every transfer backend, or a declared refusal on the
    page. Where a ruling is still open (a pattern, a missing directory, a
    relative path on an embedded mount) the page shows what each backend
    does until it is made.

## Non-goals

- Shell dialects. `CommandFrame` is read, not redesigned.
- A host-wide terminal default (ruled out 2026-11-22).
- Nested containers.
- The mechanisms of later landings, beyond what "The layers" and the
  guarantee fix: who owns each decision and what the result must be.
- The `mkdir` option on transfers (#1805): on the 0.23.0 roadmap, with its
  own rulings, and not designed here.

## Anti-goals

- A page, a test suite and a product that all read one function.
- A change of behaviour that is not a visible difference in the record.
- A bed check that passes when the work was done as root, or when `user=`
  was ignored.
- A harness that plugs in at a seam the product reads, and so records its
  own effect.
- A restructure that lands as one change, or a landing that rewrites the
  tests that pin the behaviour it moves.
- A sentence in a design that states a mechanism works before it has been
  measured.

## Constraints

Rulings that stand:

- `exec()` is a short-lived `run()` (2026-11-20). The ruling is a pooled
  session where the host can open more than one and the `run()` session
  where it has one line; today's code has one known exception (#1802).
- A container's `exec` is one `docker exec -i … sh -c` command on its
  parent's `exec`, on every parent (2026-11-20, as amended 2026-11-23).
- `terminal` is a per-call or per-session bool. Unset is never refused as a
  choice of terminal; an explicit mode a host cannot offer is refused by
  name (2026-11-22). A session keeps its mode for life.
- The local host's `run` and `exec` default to no terminal (2026-11-21).
- On ssh, a session without a terminal refuses a switch of user and `sudo`,
  and `exec` refuses `expects` (2026-11-22). It is an ssh ruling: the local
  host does all three on a pipe. A proxied login or a session setup hook
  withdraws ssh's no-terminal mode for the whole host.
- A container's `exec(terminal=True)` was refused on purpose (2026-11-23).
- A command otto itself issues is never refused only because of the terminal
  mode chosen for it, and reaches an overriding host class through its
  public `exec` (2026-11-26).
- An otto implementation gap is not a `Limitation` (2026-11-13 rule 4).
- A contract is written first and seen red where a path diverges; a red cell
  is fixed or declared, and the assertion is never softened (2026-11-13
  design, lines 52-63 and 76-78). A cell that is broken today carries a
  strict expected failure naming its issue
  (`tests/conformance/conftest.py`, the `expected_failure` hook).
- What a contract expects is read off the lab entry's facts, never off the
  host's own resolver (`tests/conformance/_entry.py:9-15`).
- Custom registration is core, and a custom class has parity with stock.
- Public import paths survive moves. A change is breaking only when a user's
  setup, inputs or parsed output stops working, judged against 0.22.0.
- Performance is counted in local file operations: the path system calls of
  a command's whole process tree (the 2026-09-26 import-cost design, §3).
  What otto does on the remote host is not counted and is not a concern;
  otto's own start and its Python imports are (Chris, 2026-12-08).
  - Each landing that changes a product module reports, for each surface it
    touches, the total and the workspace counts before and after, on one
    interpreter and one fixture. It also reports the running total since
    landing 4, so that several small rises cannot pass one at a time.
  - Start-up, help and completion surfaces do not rise. A host command
    surface may rise by an allowance Chris sets as a number before landing 4
    ("very minimal", 2026-12-07). Room under a ceiling is not an allowance.
    A ceiling moves only by the allowance, in the commit that spends it. The
    local `exec` surface has about three operations of room today
    (`scripts/import_budget.py:955-962`), so the number is in practice a new
    ceiling.
  - The shape that keeps it so: a route, a file client, a transition and a
    transfer backend are each registered by reference and loaded on first
    use (§4.2 of that design). The planner must read their small metadata
    and import none of them, and the session core must import no route.
    Splitting `session.py` is not a reason for a verb to load more files:
    any rise comes out of the allowance above, like every other. An ssh
    `exec` loads otto's own telnet module today (`session.py:105`). It
    should stop because the core imports no route, not for a saving anyone
    has measured. No branch on what is already imported (§5.5), and no
    search of the disk for implementations.
  - The plan checks that each surface it reports exists and reaches the
    path it is named for. The local host has no `login`, so a surface built
    on it would not measure the bridge. Both ssh surfaces stop at a refused
    connect (`scripts/import_budget.py:973-1005`), so no surface today
    reaches a session opened over ssh, a switch of user, a placement or the
    bridge. A landing that adds code on one of those paths adds a tracked
    surface that reaches it, or says in its report that the path is not
    measured.
- The bed is shared. The conformance lane's watchdog was 1,650 s against
  1,499 s on its last run when this was written; since the frame
  contract it was 2,250 s against a slowest measured run of 2,083 s, and
  since the path contracts it is 2,550 s against 2,311 s on a quiet
  machine.

New here, not an earlier ruling: no container cell is published until
identity and stopping hold inside a container. A container cell may exist in
the suite before that, unpublished, with strict expected failures, so that a
container's fixes have a contract seen red first.

Chris, 2026-12-09: Docker is a key part of this work. So container cells
are no longer something that may exist: they enter the suite with the frame
contract (see "Two contracts on every session"), unpublished, on a unix ssh
parent. (This said "and on the local parent" until Chris ruled on
2026-12-12 that containers are supported only on a remote host; see "A
container is on a remote host".) The paused container-cells design
(`2026-11-19-container-cells-design.md`) waited for `exec` to be a
short-lived `run` on every host family, which is done. Its cell definitions
are reused where they still hold. Its ordering of a stop fix and an identity
fix before the cells stays superseded.

## Approaches

1. **Declare and plan; structure stays.** Does not shrink `ShellSession`.
2. **The byte path as the unit, one session core** (chosen by Chris).
3. **A full layer stack** of five objects. More interfaces than needed.

"The layers" below is approach 2 written out as responsibilities. It is not
approach 3: a layer needs no object or module of its own, and layer 3 is
functions over today's sessions.

Within approach 2 the order of steps is the design: record what the code
does; move each decision to one place with the record's outcomes
unchanged; change
behaviour one reviewed difference at a time; move the structure underneath.

Revision 4 took each step across every subject before starting the next, so
the ability to be a named user arrived fourth, behind the consolidation of
every session decision. This revision records both subjects first, since a
record changes no product code, and then takes identity through the
remaining steps before sessions (ruling 1):

| # | Landing | Product code | What a user gets |
|---|---|---|---|
| 1 | Identity: the record and the page | none | A page that says, before they hit it, whether `put --user X` on their kind of host works, by what means, or why not |
| 2 | Identity: the contract on the bed | none | The page says which rows the bed has measured. Every known break is a tracked expected failure |
| 3 | Sessions and terminal mode: the record and the page | none | The rest of the page: which session and which terminal mode each verb takes |
| — | Before landing 4: the seams | none | Nothing they can see. The layers' boundaries are written out and approved |
| 4 | Identity: one planner and one executor, no outcome changed | moved; what otto types may change, no outcome does | Nothing they can see |
| 5 | Identity: the guarantee holds on unix hosts | changed, one pull request per shared mechanism | The ability to be a named user on `run`, `exec`, `put`, `get` and `login` |
| 6 | Sessions and terminal mode: bed legs, the session half of the plan, one refusal | moved, then errors changed | A refusal that carries a stable reason; a dry run that refuses what a live run would |
| 7 | The terminal gaps and `mkdir` (#1805), in an order Chris sets | changed | The gaps filled |
| 8 | The restructure: finish under the seams | restructured | Containers on any parent; application shells and named sessions on a one-line host |
| 9 | The other host verbs, in a later wave of 0.23 | changed, one pull request per helper that decides for itself | Every host verb built from the operations acts as the user that applies, and takes `--user` |

Landing 3 comes before landing 4 because the identity decision and the
session decision share code: whether a user's `exec` may run without a
terminal reads the user's credential, the line, and what the call needs
(`unix_host.py:1108-1114`, `session.py:7576-7588`). Landing 4 moves that
code, so the record that checks it must already vary the session inputs.
Landing 5 is a stream of pull requests and does not hold up landing 6.
Landing 9 can start once landing 5 has the seam it asks through, and holds
up nothing.

What identity first costs:

- Application shells on a console, which Chris called a key gap, are in
  landing 8.
- An `AppShell`'s `user=` has no bed contract until landing 6, and a
  container none until container cells exist. So landing 5 fixes `run`,
  `exec`, `put`, `get` and `login` on unix hosts with a contract seen red
  first; an
  `AppShell` fix waits for landing 6, and a container's breaks stay listed
  on the page with their issues until landing 8 fixes them against container
  cells.

## The layers

Approved (ruling 5). What each part of the code is for, and what it may not
decide. These are four responsibilities, not four classes or a count of
modules. They are decided here, before landing 4, so that every landing
after the records moves code toward them and the restructure has nothing to
undo.

| Layer | Its one job | It knows | It must not decide | What it offers upward |
|---|---|---|---|---|
| 1. Access | Reach an endpoint as an account | The endpoint and its hops; the credential it logs in with and that credential's realm; the protocol; which terminal modes the endpoint has, and how many clients and channels at once | Who the work is for; what a verb does; a shell command; who owns a file | A route or a file client, opened as a named access account. Its facts. Close and abandon |
| 2. Session | Turn a route into a shell that one caller owns at a time | The command frame; unread bytes; the terminal mode, fixed for the session's life; the session's state and lifetime; who holds the line; what a stop did | A credential; the user; an elevation; where a file goes | Take a session by stated needs. Send, expect, run one framed command. Hold it exclusively and hand it over. Release it, or declare it unusable |
| 3. Identity | Make the work happen as the user | The user and where that answer came from; the access account; the transition from one to the other and what it needs of a session; who answers each prompt | The protocol; how a backend copies bytes; a terminal default | "A session that is U" and "this command as U", from one planner and one executor. A scoped switch and its undo. A terminal that is U |
| 4. Operation | Do what was asked | The command or the application; the source, the destination and their paths; the placement contract; the result | A credential; a session of its own; a `su` or `sudo` line of its own | `run`, `exec`, a named session, `AppShell`, `put`, `get`, `login` |

An operation is built from layer 3's sessions and commands, and from
carriage. Two uses by an operation go below layer 3, and no other may: a transfer's native
carrier takes a file client from layer 1, opened as the account layer 3's
plan names, and nc opens a socket to the endpoint, which layer 1 reaches for
it. A container's provider is built on a session on its parent, as the
parent's own user; the container's user is docker's `-u`.

A command, a named session, an application shell and a `login` never see the
access account, so they cannot do the work as the wrong user. A transfer's
carrier can: it holds a client opened as the access account. What stops it
is the transfer's plan, not the layering. Layer 3 makes that plan as part of
its one answer, and the transfer follows it. Carriage writes the destination
itself only where otto got in as the user, in the same realm, and the
carrier's own write is declared, and checked on the bed, to meet the
placement contract. Otherwise carriage ends at a stage. An operation never
chooses a credential or an account, and no authority that carriage has
stands in for placement.

**How each operation is built.**

| Operation | Built from |
|---|---|
| `run` | A command on a kept session that is U. For the host's login, and for a user reached by a transition, that is the host's kept session, and a switch for one call with its undo is one hold on it. For a user otto gets in as themselves (part 2) it is a session opened as them; what `run` keeps of it between calls is for landing 5's addition |
| `exec` | The same command engine on a borrowed session that is U; on a one-line host, the kept session, held for the call (2026-11-20). On a container, one `docker exec -i -u U` command run by the parent's `exec`, with no session kept in the container (2026-11-20, amended 2026-11-23) |
| A named session | A session taken once and kept. It opens as the user that applies where it is opened, and a switch on the handle is still the handle's to make. Its terminal mode is fixed when it opens |
| `AppShell` | A session that is U, its own or a borrowed handle's, held exclusively until the application exits. The application supplies how it starts, prompts and exits, and nothing about getting in |
| `login` | A session that is U, with a terminal, whose bytes are then handed to the person's terminal until they leave |
| `put` | Bytes carried to a stage, or straight to the path, and placed as U |
| `get` | The source read as U, into a stage or straight out, and the bytes carried to otto |

**A transfer is two decisions.**

- *Carriage* moves the bytes. A native carrier (sftp, scp, ftp, `docker cp`,
  a local copy) uses a file client from layer 1. A command carrier (nc, the
  shell backend) uses layer 3's command runner; nc also needs a socket, and
  two things at once on the host, its listener and its control commands.
- *Placement* is one contract for every backend, in part 4 of the guarantee.
  A carrier may write straight to the destination only where what it does
  there matches that contract. Otherwise it ends at a stage, and one command
  as U puts the file in place.
- A carrier that logs in with accounts of its own (ftp) has done its whole
  job when the bytes are carried: its accounts are its own business. The
  term's session then takes over and puts the file in place with the host's
  accounts (Chris, 2026-12-08). So such a carrier always ends at a stage,
  also where its account has the user's name. scp and sftp ride ssh, so
  their accounts are the host's.
- A stage has a path in each namespace it is used from. An ftp server may
  show other paths than the shell; they are taken to be the same unless the
  host's entry maps them.
- The plan for a transfer is layer 3's: who carries; whether carriage may
  write the destination itself; where the stage is; and which account makes
  it, hands it across and removes it. Layer 4 owns what the placement
  contract says, and layer 1 the file client and its paths.

**Each surface, read against the layers.**

| Surface | Layer 1 states | What follows |
|---|---|---|
| ssh | Routes with and without a terminal, many channels, sftp and scp clients | The no-terminal refusals stay a stated policy, not a fact about pipes |
| telnet | Terminal routes; one client or many, by its options | The session layer reads that fact, never the word "telnet" |
| console | One line, one client | Every operation holds the line for as long as it needs it: a command, an application, a `login`, a switch. Whether a named session there is a nested shell under such a hold or shares `run`'s state is for the addition before landing 4; today it is refused (`session.py:8060-8067`) |
| local | A process, on a pipe or a terminal; the file system as its file client | Work as another user is an isolated process. The invoking user's path must stay as cheap as it is, and the landing that adds the other reports the local surfaces |
| A container | A route made by entering the container through a session on its parent, as the parent's own user, with docker's `-u` naming the container's | A container's users are their own realm. Its `run` and `login` need of the parent what its `exec` already gets |
| embedded | A route with no login | No users, and none invented |
| ftp | A file client that logs in with accounts of its own. Its paths are the shell's unless the host's entry maps them | Carriage is its whole job. The term's session places the file and makes its ownership right with the host's accounts |
| nc, the shell backend | Nothing of their own, but nc's socket to the endpoint, which layer 1 opens through the hops | They are carriers built on layer 3's commands |

**What the tables leave out.**

- A verb built from otto's own commands (a file verb, a kernel-module verb,
  a product's install, the command of a `reboot`) is not an eighth
  operation. It is a use of
  `run`, `exec`, `put` and `get`, and part 7 of the guarantee covers it.
- The probe and a tunnel work on layer 1 itself. The probe opens connections
  of its own on purpose, to measure whether each protocol gets in
  (`survey/engine.py:1135`, `1619`). They are not built on the operations.
  Nor are `power`, `forget-key`, `logout` and the wait after a `reboot`,
  which must work when the host cannot be reached as anyone (part 7).
- A facility that runs one command and keeps no shell (an ssh exec request,
  `docker exec`) is a route that lasts one command.
- The operation hands the planner its protocol, since it knows its carrier.
- The session setup hook runs after the user is reached, so it belongs to
  the session an operation is given and sits above layer 3. The dry-run twin
  is a route that reaches nothing. The login bridge hands a route's bytes to
  the person's terminal.
- `as_user()` is state of the host today, not of the task that entered it
  (`privilege.py:271-282`). Part 1 fixes a call's answer at its start, and
  the addition before landing 4 says whose state it is.

**Where the code departs from this today** (line numbers from the tree named
under "Why"):

- One switch on the term's name builds every session over a term and refuses
  any other name (`session.py:7966-8086`), so a registered term gets
  connections and no session.
- The login's own chain is replayed by three loops (`session.py:7646-7651`,
  `interact.py:659-661`, `729-731`), beside the switch engine's own walk of
  a chain (`login_proxy.py:855-859`). A scoped switch is undone in two
  places (`privilege.py:850-880`, `session.py:5673-5749`).
- A user is reached by the five means under "Words", each with callers of
  its own, and by a sixth the guarantee removes: a change of owner after
  root's copy.
- Placement lives in at least four places that do different things:
  `elevated_transfer.py`, the shell backend's move (`transfer/shell.py:1662`),
  the sftp client's own put, and a container's copy and change of owner
  (`docker_host.py:1536-1565`). scp, ftp's store, nc's listener and the
  local copy each write the destination their own way too.
- Whether a switch needs a terminal is asked across three modules
  (`host.py:3273`, `unix_host.py:1108`, `session.py:7576`).
- A container's `login` and its followed logs take the parent's ssh
  connection themselves (`docker_host.py:1380`, `docker/observe.py:607`), so
  on a parent with a proxied login they run docker as the account the login
  goes through.

## What `user=` guarantees

Approved (ruling 2). The layers say which part of the code holds each rule
below. Parts 3 and 4 follow from the three things that hold in every
operation. Parts 1, 2 and 5 are policy that layer 3 holds in one place; the
layers do not derive them, which is why each point in them was Chris's to
rule on.
The record is read against the guarantee and the bed contract asserts it.
Landing 5 makes it true on unix hosts for `run`, `exec`, `put`, `get` and
`login`, landing 6 for a named session and an `AppShell`, landing 8 for a
container, against container cells, and landing 9 for the other verbs
(part 7).

To the person it looks as if the user they named, holding credentials of
their own for everything, did the work, with nothing in between (Chris,
2026-12-08). That covers every way otto reaches a host as a user: `run`,
`exec`, a named session, an application shell, `put`, `get`, `login`, and
the commands otto types itself to carry a transfer. Where the host has the
user, a permitted means of being them exists, and that means can be combined
with what the call needs, the call is not refused.

A call is supported, and then it meets all of this, or it is refused and the
page says so. Nothing is let through that leaves the work done as another
account than the user (Chris, 2026-12-08). A refusal comes before the
payload is carried, and names what is missing: otto first becomes each
account the plan names, and checks the stage and its paths. What fails after
that (a permission changed, a connection lost) is a failure of the run,
cleaned up, and not a refusal. A denial by the host, where the user may not
write, comes at the final write and changes nothing at the destination
(part 4).

It rests on three things that hold in every operation:

- Who the work is for is decided once, before anything is opened or carried.
- Every command goes through layer 3 and runs as the account its plan names.
  A caller's command, an interactive shell, a read of the source and a write
  at the destination are always the user's.
- Every protected read and every final write is done with that user's
  permissions. Carriage and the stage may belong to other accounts, and
  their authority cannot stand in for the user's.

### 1. Who the work is for

Decided once for a call and held for all of it, its concurrent parts
included. In this order:

1. the user named on the call; for an `AppShell`, the user its class names
   where the call names none (`app_shell.py:350`);
2. the user of the innermost enclosing `as_user()`, or the user the host or
   the handle has been switched to;
3. on a container, the service's declared user. With none declared no `-u`
   is passed and the image decides. The record shows that no `-u` was
   passed; who the image then runs as is measured on a container cell;
4. the host's login: the account the first credential that applies to the
   host's term gives (`login_proxy.py:346-357`), and where that credential
   declares a chain, the account the chain ends at. On the local host, the
   user otto runs as.

The answer is the same for every verb. Three points in it are changes from
today. Chris approved all three on 2026-12-08 (ruling 2):

- **A credential scoped to a transfer's protocol says how that protocol gets
  in, not who the file is for.** Today each protocol's first credential is
  also its default user. With the credentials `ftpuser` for ftp and then
  `admin`, a `put` over ftp works as `ftpuser`, and the same `put` over nc
  as `admin`. Approved: both are for `admin`, and a relative path is taken
  from `admin`'s home. It replaces the default user per protocol that
  revision 9 kept. The order of the credentials still picks who each
  protocol logs in as (the 2026-09-13 credential-scope design). The other
  choice keeps a default user per protocol as a named policy, and the page
  then says that changing the backend can change the owner.

  What follows, since a call is supported or refused (Chris, 2026-12-08):
  - Where the two accounts are the host's own (a unix host's ssh account
    beside its telnet login), the file is carried as the protocol's account
    and placed as `admin` through a stage. That needs an account that can
    hand the stage from one to the other, which today means one that can
    elevate. Where none can, a `put` that works today, as the protocol's
    account, is refused (part 5).
  - Over ftp the accounts are ftp's own business. Where its credential
    names an account the server accepts and the bytes can be carried, ftp
    has done its job, and the term's session takes over: it puts the file
    in place as `admin`, with the host's accounts (Chris, 2026-12-08). Otto
    never takes an ftp account for a host account because the names match,
    so a put over ftp always passes through a stage the term's session can
    reach. His words spoke of ftp; his approval of this document carries
    the same rule to every protocol.
  - What the term's side needs is the stage's path as the shell sees it,
    which is ftp's own path unless the host's entry maps it, and a way for
    `admin` to take the file: nothing more where the server wrote it as
    `admin`'s own account, and otherwise an account that can hand it
    across. Where it has neither, the transfer is refused before the
    payload is carried, and the refusal says which was missing.
- **A named session takes the user that applies where it is opened**, an
  enclosing `as_user()` included, and keeps it for life. So a session opened
  inside `as_user("root")` is root's after the block has ended, until it is
  closed: the block no longer bounds what it granted. Where the block's user
  is not root, the session also loses what only the login could do, its
  `sudo` for one. Today such a session is the login's on a unix host and on
  the local host (`host.py:3577-3583`, `3621-3627`; the 2026-06-27 per-session-user
  design), and on a container it is the user of the live `run` channel
  (`docker_host.py:999-1013`). On ssh, a session opened without a terminal
  inside the block is refused where the block's user is reached by a switch
  (2026-11-22); today it opens, as the login. An `AppShell` that opens a
  session of its own takes that session's user, so it changes with it,
  unless the call or its class names one. An `AppShell` on a borrowed handle
  uses that handle's user unless the call or its class names one. The other
  choice is today's: a session opened inside the block is the login's, as a
  stated exception to the order above.
- **The answer is fixed before concurrent work starts.** A transfer with
  several files in flight asks once. Today a backend built with no user
  reads the session's current user again for each command
  (`unix_host.py:666-701`, `privilege.py:271-282`).

### 2. Getting in, and becoming the user

Layer 3 names the access account and the transition, from what each provider
can offer, the credentials and their scopes, the handle a call is on and
what the call needs. Layer 1 opens as the account it is given and chooses
nothing. The order is Chris's (2026-12-08):

1. **Already the user.** Where the session or handle the call is on is the
   user already, nothing is done. On the local host that is the user otto
   runs as.
2. **Get in as the user themselves**, where a credential of theirs applies
   to the protocol and declares no chain, and the provider can open a login
   of theirs. Nothing is altered afterwards. This holds for every operation.
   Today `exec`, scp and sftp do it, `run` types a switch into the login's
   session instead (`host.py:2737-2761`), and `login` refuses. On a
   container the route is opened as the user by docker's `-u`, passed as
   written (a name, a uid, or `uid:gid`): layer 1 does it with the value
   layer 3 gives, it needs no credential, and a name the image lacks fails
   inside docker. A call on a handle the caller holds, and a call on a line
   that serves one client and is in use, cannot open a login: they take a
   transition on that handle or line, by step 3.
3. **Otherwise take a transition to the user.** On a held handle or a line
   in use it starts from the account that handle or line is at. Otherwise it
   starts from the host's login, the fallback account that makes the other
   users reachable: layer 1 logs in as the account the login's chain starts
   from, and the chain is replayed. Where that already reaches the user,
   nothing more is done. Otherwise the transition is the first of these
   that applies:
   - the chain the user's credential declares. A declared chain is how otto
     becomes that user for every operation: a command, a `login`, and the
     commands of a transfer that run as the user. Today a transfer reaches
     such a user through root instead and never types the chain's password
     (`elevated_transfer.py:366-380`; #1634);
   - a switch answered with the user's own credential, where one applies to
     the protocol and step 2 could not open a login: the call is on a held
     handle, or on a line in use;
   - for a user other than root with no credential that applies, a plain
     switch where it is not challenged or the caller gives a password;
     otherwise through root, naming a shell where the account's own refuses
     a login (`su -s /bin/sh`);
   - for root with no login of its own, elevation.

   Elevation is by the account the session is at: the access account where
   the login is direct, and the account the chain ends at where it is
   proxied. That is today's rule (`elevated_transfer.py:303-310`). A switch
   inside a container's session is a `su` typed in the container.

A transfer asks twice. Its carrier gets in with the user's own credential
for the carrier's protocol where one applies and logs in directly, and
otherwise with that protocol's default, resolved to the account it logs in
as (`connections.py:830-842`). A chain is never the carrier's to replay:
shell transitions belong to placement. The commands that run as the
user are planned by the order above, on the term. Where the carrier got in
as the user and its accounts are the host's (scp, sftp), its own write is
the user's. ftp's accounts are its own, so the term's session always places
what it carried (part 4).

`as_user()` names the user for the calls inside it, and each call gets there
by this order. Today it switches the host's kept session when it is entered,
whatever credentials the user has (`privilege.py:824-831`).

Credentials are chosen by their scope. The order of the credentials picks
the host's login and each protocol's default; it does not fix every call's
access account. A credential scoped to another protocol is not borrowed to
answer a switch on this one (`login_proxy.py:289-303`).

**No fallback to a switch** (ruled 2026-12-08: "If someone has incorrect
credentials for a direct user, they should be denied"). A user whose own
login the server refuses is a refused credential, and the call ends there
(see "It fails closed" below). Chris's order makes the host's login the
fallback for a user who has no login of their own; it does not say what
follows a login the server refuses. A setup where `su` to U works
and the server will not let U log in says so in its entry, by giving U's
credential a chain through the login. Today `run(user=U)` works on such a
host without one, by the switch, and `exec(user=U)` fails. The other choice
falls back to the switch, which keeps that `run` working and hides a
declared credential that is wrong.

**Root's refused login** (ruled 2026-12-08). Root follows the same rule as
any user: a declared direct credential that the server refuses denies the
call. Servers commonly refuse root's login by policy, whatever the password,
so the entry for such a host says so: it declares root as reached through
the login, by a chain, or gives root no direct credential, and otto then
elevates. Today a transfer as root moves on from a refused login to
elevation (`elevated_transfer.py:153-205`; #1634). That fallback goes, and
the refusal says what the entry needs. Nothing is tried and remembered, and
no refused login is made on the way.

**A transfer whose carrier got in as another account.** Becoming the user is
then not the whole of it: the file must still cross from that account's
stage to the user. Today only root makes that crossing privately
(`elevated_transfer.py:13-45`). Where no account can elevate, the
combination is refused as "cannot be combined" (part 5), unless the carrier
types its commands as the user (nc, the shell backend) or what it carried is
already the user's on the host. An account's name alone shows neither who
owns the file nor that a hand-over is needed. Landing 5 measures
whether a crossing without root exists before one is promised. A registered
proxy that changes what the shell can see needs the stage's path in that
view, like any other namespace.

One planner chooses the transition and one executor carries it out: the
lines typed, the credential that answers each prompt, the proof of who the
shell now is, and the undo. A command, a `login` and a placement use the
same one.

It fails closed:

- Otto uses the permitted means, in the order above. A credential the host
  refuses ends the call. It is not a reason to try another way: a refusal
  does not say the password was wrong, and another way would hide a
  credential that was declared and is wrong. There is no exception for root
  (ruled 2026-12-08). A password the caller gives and the host refuses ends
  the call too.
- What only the host can tell (which of `sudo` and `su` elevates) is found
  out by one owner in layer 3 and remembered for one
  endpoint and one access account until the connections to it are rebuilt,
  no wider. Whether `su`
  asks is read from the credential and the proxy's settings, and found out
  only where they do not say: trying costs a refused authentication and a
  wait.
- Four outcomes are told apart: no means exists, and the refusal names what
  is missing; the pieces exist and cannot be combined; the host refused a
  credential; the connection failed.

**`sudo=True`.** The work runs as root, and the user by part 1 is who
elevates. Whose password answers, if one is asked for, follows from how the
host elevates: theirs for `sudo`, root's for `su` (`privilege.py:684-690`).

### 3. What a command, a session and a `login` get

- The user's id, groups and permissions, including what they may not do. A
  container given `uid:gid` gets the group written, not the user's groups.
- `as_user()` on a host names the user for what is run and opened inside
  it, a `login` included: it is part 1's second answer. How each piece of
  work inside gets in is part 2's, so a block for a user with a credential
  of their own does not make the work inside go through the login. Whether
  entering a block for a user reached by a transition still switches the
  kept session at once, as today (`privilege.py:824-831`), or when a `run`
  first needs it, is for the seams addition. A handle's own `as_user()`
  covers that handle's calls, and is a switch on that handle.
  `switch_user()` on a host stays a switch of the kept session: the caller
  asked for one.
- `login --user` takes any user the host has. A person is at the terminal,
  so a prompt otto has no answer for is theirs to answer.
- The working directory, the umask and the environment (a login shell's or
  not) follow the means and the credential's settings. The record shows
  them and the guarantee does not promise them.

### 4. What a transfer gets

- **`get`.** The source is read, and a directory listed, as the user. A file
  they may not read is not fetched, and nothing is written locally. The
  local copy belongs to whoever runs otto: a user on the host names no
  account on the machine otto runs on.
- **`put`.** The final write is the user's. A file it creates is theirs, and
  so is a directory it makes. `mode=` sets the mode where it is given. A put
  the user may not make is denied by the host and changes nothing at the
  destination. That is a failure of the run and not a refusal: a permission
  on the destination is only met when the user writes, while an unsupported
  combination of identity or stage is refused before the payload is carried.
  A put that fails part-way is another case, and what it leaves is part of
  the result below.
- **Onto a file that exists** there is one result for a user who is not
  root, whatever the backend and however they were reached. Proposed: that
  of a write in place, which is what scp and sftp are expected to do as the
  user (not measured; landing 2 measures it). The file keeps its owner, its
  mode and its links, and
  the put fails where the user may not write the file. Keeping the owner of
  a file that was already there is the contract; it is not another account's
  ownership let through. An elevated transfer already does this
  (`elevated_transfer.py:26-29`).

  Two paths differ today, both on purpose. Neither is changed before Chris
  has seen the measurements and the cost, in landing 5's placement pull
  request:
  - The shell backend writes a verified temporary file beside the
    destination and renames it over it, so an interrupt or a failed check
    never leaves a short file at the real path; the bed's chaos lane asserts
    that (`transfer/shell.py:1583-1595`). The rename needs only the
    directory, so it also replaces a file the user could not have written in
    place, and the file changes owner and mode. A sticky directory narrows
    that: in `/tmp` the kernel lets only root, the file's owner or the
    directory's owner rename over a file, so a non-root user's `put` onto
    another user's file is refused there as a write in place is, and the
    replacement happens for root, and for any user in a directory that is
    not sticky. Landing 1's record shows both. Proposed: keep the rename
    only where permission, owner, mode and links come out as a write in
    place would leave them, and write in place otherwise. The owner and the
    link count alone do not show that: a user's own file can be one they may
    not write. Writing in place gives up the no-short-file property for
    every file it writes that way, and it fails onto a program that is
    running, where a rename
    succeeds. The chaos lane's assertion narrows to the cases that keep the
    rename. Chris sees that cost with the measurements.
  - Root reached by elevation replaces the destination with a new file of
    its own and never writes through what is there
    (`elevated_transfer.py:22-25`, `53-56`). Root over its own login writes
    as the backend does. So for root the result depends on how root was
    reached. Making it one costs either that protection, or room for the
    file twice on every put on a host whose login is root. Both are observations of today, not two conforming
    results. Until Chris rules the page shows both, and landing 5 is not
    done until one result is ruled, built and checked.
- **Paths.** A relative path on the host is taken from the user's home,
  with one exception: a `put`'s relative destination (or the default one)
  is taken from the host's `default_dest_dir` where that is set. A `get`'s
  relative source is always taken from the user's home. That is what an
  elevated transfer does today (`elevated_transfer.py:78-80`), and
  `RemoteHost._resolve_dest` already joins a relative destination onto
  `default_dest_dir`. A relative path on the local side is taken from
  otto's working directory, as Python takes it.
- **`~` is a home** (Chris, 2026-12-10). A path whose first part is `~`
  (the whole path `~`, or one starting `~/`) names a home, on every
  transfer backend:
  - on a remote host, the home of the user the transfer is for (part 1):
    with no user named the host's login, with a user named that user
    (`user="root"` included: root's home), and inside `as_user()` the
    block's user;
  - on the local side (a `put`'s source, a `get`'s destination), and on the
    local host, always the home of the account otto itself runs as
    (Chris, 2026-12-10): the account of the process's real user id
    (`os.getuid()`), looked up in the account database (`pwd.getpwuid`).
    Nothing else moves it: not the reservation identity (`--holder
    USERNAME`, "check reservations as USERNAME instead of the current
    user", `otto.reservations.identity`), which is a separate mechanism;
    not a user named on the call; not an `as_user()` block; not `$HOME`,
    so an exported `HOME` or `sudo -E` does not move it either. Under
    `sudo otto` the real user is root, so it is root's home. This differs
    on purpose from the `~` in otto's own settings (`known_hosts`,
    `home_root.py`), which `Path.expanduser` takes from `$HOME`: those
    name otto's configuration, this names a file a person moves, and the
    two are documented side by side.

  **The order.** `~` is resolved first, before `default_dest_dir`, before
  a path is joined to a home, and before a recursive transfer asks whether
  the source is a directory or walks it (`recursive_transfer.py`). The
  result is absolute, so `default_dest_dir` never applies to it. So `~/a`
  and `a` name one file for a `get`'s source, and for a `put`'s
  destination on a host with no `default_dest_dir`; with one set, `a` is
  under it and `~/a` is still in the home. On the local host with a user
  named they differ too: `a` is that user's (part 1), `~/a` is otto's
  own. Both differences are ruled, and the page shows them.

  **The rest of the path's first part.** A first part that starts with
  `~` and names something else (`~name`, `~name/a`) is refused before any
  byte moves, until Chris rules on it, because backends would otherwise
  differ on it. A `~` that is not the first part (`a/~`, `a/~b`) is an
  ordinary character and travels as written. So a backend never receives
  a path whose first part starts with `~`. A file really named `~` is
  reached through a path whose first part is something else: `~/~` in the
  home, an absolute path elsewhere. `./~` does not work: the transfer API
  takes `Path`, and `Path("./~")` is `Path("~")`.

  **One decision, one place.** The rule is pure path composition in
  layer 4, beside `against_home` (`elevated_transfer.py`), which already
  takes a relative path from a home: the two become one function that
  takes a path and the home and returns the absolute path. The home is
  measured by the measurement the stage already needs, `account()` in
  the same module (UID, GID and home, through the shell's `~name`, which
  reads the account database the way `getpwnam` does, LDAP and other NSS
  accounts included, and never `$HOME`). It is extracted into layer 3's
  executor for every backend, not restated. No backend expands `~`, and
  no carrier's own idea of it (an sftp server's, a shell's, none at all
  where nc or the shell backend quote the path) decides the result.

  **ftp.** The resolved path is where the file is placed, not what ftp is
  handed. ftp ends at a stage, like any carrier with accounts of its own
  ("What a transfer gets", above): it carries to the stage's path in its
  own view, mapped where the host's entry maps it, and the term's session
  moves the file from the stage to the resolved path as the user. A
  `get` is the mirror. So ftp needs nothing of its own for `~`, and it
  never resolves `~` against its own account.

  **Through a proxy, the home is the end user's** (Chris, 2026-12-10): the
  account at the end of the chain, never the account otto got in as, and
  in a chain of several hops only the last account counts. On the bed's
  `mysql` proxy user, reached from `vagrant`, `~/a` is under the home the
  account database names for `mysql`, never `/home/vagrant/a`. Four ways
  to get it wrong, and the rule that closes each:

  - *Asking the access account.* The carrier logs in as the access
    account, so its own idea of `~` (an sftp server's, an ftp server's) is
    that account's home. Closed by resolving before the carrier.
  - *Trusting `$HOME` in the switched shell.* Whether `HOME` follows a
    switch depends on the switch: util-linux `su` sets it even without
    `-`, but not with `-m`; `sudo` follows its `env_reset` and
    `always_set_home` policy; a registered proxy can do anything, and
    the shipped e2e test's `sudo su -s /bin/bash mysql` is one such. So
    neither `$HOME` nor the shell's bare `~` after a switch is read.
  - *Resolving for the configured name instead of the reached one.* The
    home is looked up for the user the switch proved it reached: the
    name the identity probe answered (`id -un`, `login_proxy._resync_shell`),
    not the name the entry asked for. An empty answer (a userland with no
    `id`) proves liveness only, as it does today, so it proves no
    identity: a `~` on that session is refused.
  - *Looking in the wrong view.* The account database answers the same
    whichever account asks only while the shell sees the same files. A
    switch through `su` or `sudo` does not change that, so the lookup may
    run on the login's own session, as `account()` does. A registered
    proxy that changes what the shell can see (a chroot, a container; see
    "The layers") needs the lookup run in the reached account's view, as
    it needs the stage's path there.

  A lookup that finds nothing, an answer that is not an absolute path,
  and a home that does not exist refuse the transfer before any byte
  moves, and none of them is ever answered with the access account's home
  or any other fallback. Debian and Ubuntu packages often give a service
  account the home `/nonexistent`, and the guests' `mysql` may be one (the
  Vagrantfile installs the package without naming a home; not yet read
  off a guest). The plan reads it; if it is, the lab's provisioning gives
  the proxy user a real home, since a proxy user whose `~` is refused
  checks only the refusal.

  **Other kinds of host.** In a container, `~` is the home, in the
  container's own account database, of the user the transfer is for, in
  part 1's order: the user named on the call, then the `as_user()` block's
  user, then the service's declared user, then the user the image runs as
  when none is declared. `docker cp` takes no user and writes with the
  daemon's rights, so it is a carrier like any other whose write is not
  the user's: it carries to a stage, and a command in the container as
  the user puts the file at the resolved path (a `get` is the mirror),
  under the contract above. A numeric user with no entry in the
  container's database has no home: `~` is refused. A host with no
  account database otto can read (an embedded console or telnet target
  without one) is a declared gap: `~` is refused there, before any byte
  moves. Both are checked in landing 8, with the container cells and the
  one-line hosts.

  Today no transfer resolves a `~` in its path arguments
  (`src/otto/host/transfer/`, `elevated_transfer.py`); `account()`
  resolves `~name` only to measure a home. So what each backend does with
  one is not known, and the record measures it (landing 1).
- **Any backend, one result.** Changing the transfer backend does not change
  the owner, the mode or a denial. For root onto a file that exists that
  does not hold yet (above). Carriage may be any account. Where otto
  got in as the user over a carrier whose accounts are the host's (scp,
  sftp), the carrier writes the destination itself, and its
  write must meet this contract: a backend whose own write does not is
  changed, not staged. Where otto got in as another account, carriage ends
  at a stage and a command as the user puts the file in place. A carrier
  with accounts of its own (ftp) always does. A `get` is the mirror: a
  command as the user copies the source to the stage, and the carrier
  fetches it from there.
- **The commands a transfer types.** Those that read or list the source,
  make the destination's directories, or make the final write run as the
  user. Those that carry bytes, and those that make, hand over and remove
  the stage, run as the accounts the transfer's plan names (see "The
  layers"). Every one goes through layer 3's command runner: no backend
  picks a credential, an elevation or a session. On a host class that
  overrides `exec`, that runner is the class's public `exec`, as ruled on
  2026-11-26, and the override then answers for the user it is handed.
  Authority over the stage ends at the stage. A transfer otto makes inside
  another (the fetch that ends an elevated `get`,
  `elevated_transfer.py:841`) is carriage, and does not decide the user
  again.

### 5. What is refused

| Refusal | Why |
|---|---|
| On ssh, a session without a terminal refuses a switch of user and `sudo` | Ruled 2026-11-22 |
| A container's `exec` refuses `sudo` with `user=` | Kept, and ruled with the approval of 2026-12-08. Docker's `-u root` does not show that the user may elevate, so "this user elevates" cannot be honoured there |
| An embedded host has no users | "cannot" |
| A transfer over ftp where the term's session cannot find what ftp carried: the server's paths are not the shell's and the entry does not map them | Not supported until the entry maps them (Chris, 2026-12-08). Checked on the stage, before the payload is carried |
| A combination that cannot be composed: the user can be reached and the carrier gets in as another account, and no account can hand the stage from one to the other; or a transition needs two things at once on a line that has one | "Cannot be combined". Each combination is a row on the page that names what is missing, classed "not built" with an issue unless a device makes it impossible |

Each is refused before the payload is carried, and the refusal names what
is missing. Any other refusal of a user is a break. One the record turns up
later is a break until Chris rules otherwise on its row.

### 6. What changes and what stays

Every row is today's behaviour. The rows are test cases and an account of
what changes. They are not units of work: landing 5 fixes one mechanism per
pull request and lists every row it moves.

| Today | Proposed |
|---|---|
| A container's `get(user=)` validates the user and copies with the daemon's permissions; declared `ignored` on the families page | Change (part 4) |
| A container's `put(user=)` is root's copy and then a change of owner, with root making the directories and setting the mode, so it lands where the user may not write (`docker_host.py:1536-1565`, `1590-1605`, `1731-1749`); declared `chown` | Change (part 4) |
| With no user named on a proxied login, and one set of credentials for every protocol, scp, sftp and ftp move the file as the account the login goes through | Change (parts 1 and 2) |
| An elevated transfer is refused where the account that uploads is not the session's user: on a proxied login, inside `as_user()`, and where the credentials give the transfer's protocol another account than the term's (`elevated_transfer.py:303-310`, `387-398`) | Change (part 2) |
| Inside `as_user()`, or after `switch_user`, a transfer over nc or the shell backend runs as that user, one over scp or sftp does not, and one on the local host lands as the invoking user | Change (parts 1 and 4) |
| A command as a user with no credential fails where `su` asks and no password is given, on a login that could have reached them through root | Change (part 2) |
| `login --user U` works where U's chain starts from the account the connection is opened as, and is refused where it does not: U has a credential of their own, or a chain from another account (`unix_host.py:899-907`, `919-926`, `1023-1030`) | Change (part 2) |
| `login --user U` is refused as an unknown login where U has no credential (`login_proxy.py:374-377`), though `run(user=U)` reaches the same user by a switch | Change (part 2) |
| `login` inside `as_user()` opens as the host's login: it reads its target from the connection and never from the block (`unix_host.py:896`) | Change (parts 1 and 3): it opens as the block's user. On a one-line host the block's switch and the bridge share the line, and the seams addition says how |
| The `login` bridge replays the login's chain with a credential that has no password, where a session replays it with the full one (`interact.py:659-661`, `729-731`; #736) | Change (part 2): one executor |
| The local host has no `login` (`host.py:2438-2448`) | "Not built", with its own issue (approved 2026-12-08). It is a missing verb, not a refused user |
| `put` and `get` with `user=` over ftp are refused (`unix_host.py:1208-1214`) | Change (parts 1 and 4): ftp carries as its own account, and the term's session places the file as the user through a stage both can reach. An ftp account confined to a tree of its own cannot write the staging directory otto trusts today, a root-owned sticky `/tmp` (`elevated_transfer.py:70-76`). That case is "not built", and refused, until landing 5 has measured a stage for it |
| With no user named, a `put` over ftp is written by the ftp server itself, and the file belongs to whichever account it writes as | Change (parts 1 and 4): ftp carries to a stage and the term's session places the file as the host's login. The pull request that makes this change lands the stage for a confined ftp account with it: a `put` that ftp can carry today is not refused for want of a stage otto has not built |
| `put` and `get` with `user=` on the local host are refused, and declared so | Change (parts 2 and 4): by part 2's order and part 4's placement, as on any other host. Nothing is done where the user is the one otto runs as, and elevation is asked for only where the plan needs it |
| A unix host's `put` and `get` are declared `chown` ("the user's own credentials are never needed"), and the code logs in as a user who has a credential | Keep the behaviour; correct the declaration, in landing 5 |
| With no user named, each protocol takes the first credential that applies to it, so a transfer can run as another account than `run` where the credentials are scoped that way | Change (part 1): the work is for the host's login, and the protocol's credential is how it gets in. The file's owner changes, and where no account can hand it from one to the other the `put` is refused |
| A named session opened inside a host's `as_user()` is the login's (`host.py:3577-3583`, `3621-3627`) | Change (part 1): it opens as the block's user and keeps that user after the block ends. On ssh without a terminal it is then refused where that user is reached by a switch |
| An `AppShell` that opens a session of its own takes its user from the call or its class, else the login | Changes with the row above: with no user named it takes the session's |
| An `AppShell` on a borrowed handle takes that handle's user unless the call or its class names one | Keep |
| A container's named session opens as the user of the live `run` channel (`docker_host.py:999-1013`) | Changes with the named session's row, in landing 8 |
| A transfer's backend built with no user reads the session's current user again for each command (`unix_host.py:666-701`, `privilege.py:271-282`) | Change (part 1): asked once, before the files are in flight |
| On a console, a transfer as a user other than the host's login is refused: it will not switch the one line, though `exec(user=)` there does, for the call (`unix_host.py:744-750`, `1143-1150`) | Change (parts 2 and 4): the placement holds the line and switches it for its own length, as `exec` does there. Today's refusal was written to avoid that switch of the caller's one session (`unix_host.py:732-733`), and the hold has not been measured |
| A container's `exec` refuses `sudo` with `user=`, and turns `sudo` alone into `-u root` | Keep (part 5) |
| A container's `run(user=B)` while its `run` session is open as A | Done before this work (#1788, #1793): `run` as B gets a session opened as B. What remains is a switch of user on a container's named session, which is refused (#1826) |
| A transfer as root that is reached by elevation replaces the destination with a new file root owns, and never writes through what is there | Open (part 4): an observation of today, not a conforming result. Chris rules on one result for root in landing 5 |
| A transfer as root over root's own login (root is the host's login, or root has a credential the server accepts) writes as the backend does, with no fresh file and no move | Open, with the row above |
| The shell backend writes a verified temporary file and renames it over the destination (`transfer/shell.py:1583-1595`, `1662`), on purpose: an interrupt never leaves a short file there. The rename needs only the directory, so it replaces a file the user could not have written in place, and the file changes owner and mode: for root, and for any user in a directory that is not sticky (in `/tmp` a non-root user's rename over another user's file is refused) | Change (part 4), after Chris has seen landing 2's measurements: the rename is kept where its result is that of a write in place |
| What scp, sftp and ftp do onto an existing file, onto a link, and as root is the library's own, and has not been measured | The record cannot measure it: its scp, sftp and ftp are doubles. Landing 2's contract does, with a put onto a link and a put as root onto a file another account owns. A difference from part 4 is a Change |
| A refused login for a user other than root fails the call. Only a transfer as root moves on to another means | Keep the first sentence (part 2). Change the second (ruled 2026-12-08): root has no fallback either. Where the server refuses root, the entry declares root as reached through the login |
| On ssh, a session without a terminal refuses a switch of user and `sudo` | Keep (2026-11-22) |
| An embedded host has no users | Keep: "cannot" |
| `run` as a user with a credential of their own types a switch into the login's session, where `exec` logs in as them (`host.py:2737-2761`, `session.py:7590-7599`) | Change (part 2): `run` gets a session opened as them. Where the server refuses their login and `su` to them works, `run` stops working until the entry gives their credential a chain through the login. What `run` keeps of that session between calls is for landing 5's addition |
| `as_user(U)` switches the host's kept session when it is entered, whatever credentials U has (`privilege.py:824-831`) | Change (part 2): it names the user for the calls inside it, and each gets there by the order of part 2, so work for a user otto can get in as does not take the login's session because it is inside a block. When a block for a user reached by a transition switches, and what a block keeps between its calls, are for the seams addition |
| A password given to `as_user()` is used for the kept session's switch and not for a pooled `exec`'s (`session.py:8806-8816`) | Change (part 2): the block's answer is one answer, used by every operation inside |
| A container's `login` and followed logs run docker on the parent as the parent's transport account (`docker_host.py:1380`, `docker/observe.py:607`) | Change, in landing 8: through a session on the parent that is the parent's user |
| A transfer as a user whose credential declares a chain goes through root and never the chain. Where the login may elevate the outcome is the same; where it may not, `run` as that user works and `put` fails | Change (part 2): the declared chain is how otto becomes the user, for a transfer too. Where the login may not elevate, `put` then works over nc and the shell backend, and over a native carrier wherever what it carried is already the user's on the host. It is refused as "cannot be combined" only where the plan needs a hand-over nobody can make, until landing 5 has measured a crossing without root |

The record will show more rows. Each new one gets the same treatment: a
change with its issue, or an exception Chris rules on.

### 7. What every other verb gets

Chris's test of the whole design (2026-12-08): every host verb and method
gets all of this without knowing any of it. Its conformance is a later wave
of 0.23, by his word of the same day: landing 9. Nothing in this part is in
the record of landing 1, the bed contract of landing 2 or the fixes of
landing 5.

A host has thirty-seven verbs on the command line besides `exec`, `put`,
`get` and `login`; the inventory below keeps the count. They are four
groups, and the claim differs for each:

| Group | Verbs | Inside `as_user()` today |
|---|---|---|
| One command of otto's own | The file verbs (`exists`, `ls`, `glob`, `mkdir`, `rm`, `cp`, `mv`, `read-file`, `write-file`), `lsmod`, `remove-toolchain-tools` | The block's user on a unix host and the local host, by reading the code: each is otto's own `exec` with no user of its own (`file_ops.py:168-471`). Not measured on the bed |
| A transfer, then commands | `stage`, `install`, `install-tools`, `install-dev-tools`, `install-toolchain-tools`, `load`, the log fetches | Not the block's user over scp or sftp, or on the local host: the transfer moves as the login (part 6). Landing 5's transfer rows fix that, and nothing in the verb changes |
| Root work | `install`, `uninstall`, `cleanup`, `uninstall-dev-tools`, `remove-coverage-dirs`, `remove-staged-files`, `load`, `unload`, the command of a `reboot`, `shutdown`, and the questions that pair with the removals (`is-clean`, `coverage-dirs-clean`, `staged-files-absent`) | Each site decides for itself how to be root (the table below) |
| Not built on the operations, and staying so | `power` (a power controller), `forget-key` (a local file), `logout` (a console client of its own), a `reboot`'s hard arm and its wait for the host, `probe` | No user applies. They must work when the host cannot be reached as anyone |

`is-installed` and `is-uninstalled` ask each product, whose check may be a
project's own code; the inventory classes each stock kind.

Chris's test is met when, for the first three groups:

- the user that applies, named or by an enclosing `as_user()`, binds the
  verb's work, because the operations it is built from do, and no helper
  swaps that user for root on its own;
- with no user named or in force, work on a proxied login is done as the
  account the login ends at;
- none of them names a credential, an elevation or a session.

The first group is there today, unmeasured. The others are not. These sites
decide for themselves, which is layer 3's question:

| Today | Proposed, in landing 9 |
|---|---|
| A product's root work picks `user=root` on a container and `sudo` elsewhere, unless the session is root (`product.py:1729-1808`). A plan asks the same function with the configured login in place of the session's user (`product.py:1768-1781`) | Change: it asks layer 3 for root work (see below), and the plan asks the same planner |
| `root_run` elevates unless the session's user is root (`host/errors.py:710-714`), for the link check and the fingerprint (#1710) | Change: it asks as a product's root work does |
| The kernel-module verbs, the command of a `reboot` and `shutdown` run root work through the product's helper (`unix_host.py:274-285`, `1697`, `1727`, `1759`, `1870`) | Callers of the first row; they change with it |
| The coverage sweep asks without root and then with it, and removes root-owned directories elevated (`cov_sweep.py:294-325`, `419-429`) | Change: one asked-for user per step |
| Removing staged files takes the user and the elevation from the product's helper (`staged_files.py:337-352`, `431-437`) | Callers of the first row; they change with it |
| `install_toolchain_tools` puts as the login, then switches to root to move the file and change its owner (`host.py:4727-4746`) | Change: the transfer is the user that applies's, to a place they may write; the move into the tool's directory and the change of owner are root work, by the rule below. Today the verb enters `as_user(root)` for those two commands itself. A `put` as root is the other reading of that rule and is ruled with it. A `put` as the tool's user is not proposed: it would fail into a directory that user may not write, which is the case the verb is for (`toolchain.py:31`) |
| The probe's inventory tries `sudo` and then goes without (`survey/inventory.py:245-274`), and the survey opens connections itself (`survey/engine.py:1135`, `1619`) | The survey measures layer 1, and that part stays. A command it runs as a user goes through layer 3 |

**Root work inside a block.** "Asks for root" can mean two things, and they
differ inside `as_user(U)` or under `--user U`. As `sudo=True`, U elevates:
the work runs as root, and a verb with root work fails inside a block whose
user may not elevate. As `user="root"`, the root work is root's whatever
block it runs in, reached by part 2 from the access account, and U covers
only the verb's other steps. Today a unix host does the first and a
container the second (`product.py:1729-1746`). Proposed: the first, since it
is what `sudo=True` means everywhere else (part 2), and no helper then swaps
the user that applies for root. Chris rules on it in landing 9, with the
list of verbs that elevate by their nature.

Landing 9 finds the rest. Three checks hold the result. They check the rule
above, and none stands in for it:

- an inventory, kept by a test: every verb the command line exposes and
  every public method, on every host class, with its group, the operations
  it is built from and a check that nothing inside it replaces the user. A
  verb of the first three groups that reaches the host any other way is
  listed with its issue. That list is empty for unix hosts when landing 9 is
  done, and for a container after landing 8. The fourth group is listed with
  its reason and stays;
- a rule over names, not imports: inside a higher verb built from the
  operations, nothing passes `sudo=`, enters `as_user()` or `switch_user()`,
  reads the current user, compares a user with root or takes a connection
  from the host, except the sites on a list that landing 9 empties. The
  operations themselves, and the layer 1 uses "The layers" allows them, are
  outside the rule. The import guard
  cannot hold this today: it reads import statements only, `otto.host` is
  one module to it (`tach.toml:611`), and a verb chooses elevation with a
  keyword. An import boundary is added once the higher verbs have moved out
  of the modules that hold the lower layers;
- on the bed, a check per group, sized in landing 9's plan: the first group
  with a case that must work and a case that must be denied; a transfer verb
  by the file's owner; a root-work verb per step; `reboot` and `shutdown` by
  one serial case each, since the bed is shared.

On the command line only `exec`, `put`, `get`, `login` and `probe` take
`--user` today. Proposed for landing 9 (ruling 7): the dispatcher that
builds every host verb (`otto.cli.expose`) offers `--user` on each verb of
the first three groups, by naming the user for the call. It opens and
switches nothing itself. Part 2 then gets in as them, so `ls --user U`,
where U has a credential, is one login as U and no switch. What the option
is not:

- It is not offered on the fourth group.
- It leaves alone a verb that has a `user` parameter of its own. The stock
  five do, and the probe's means "log in as this account", which is layer
  1's measurement.
- On a host with no users it is refused by name (part 5), not as "does not
  support" the verb, which is what the dispatcher prints today for a class
  with no `as_user()` (`cli/expose.py:138-139`).
- Under a dry run it announces the user and opens nothing. Entering
  `as_user()` under a dry run raises today, on purpose
  (`privilege.py:825-826`).
- On a container it is docker's `-u`.

No verb gains code of its own, and a project's own verb gets the option
where its class marks the verb as built from the operations. Thirteen product
and tool verbs already take `--owner`, which names a project and not an
account, so the help line says "the account on the host". None of this is
built or measured: landing 9's addition says how the dispatcher hands the
user down, and reports the help and completion surfaces before and after,
which may not rise ("Constraints").

## Classes of answer

| Class | Meaning | Declared by |
|---|---|---|
| accepted | The call reaches the host. The row shows the session and the means | nothing |
| accepted, against the guarantee | The call runs and does not do what the rules above say | its open issue |
| cannot | The device or a library makes it impossible | `Limitation`, unchanged, with its measurement |
| ruled | Chris decided to refuse it | the reason, the date, where the ruling is written |
| not built | Possible and absent | the reason and an open issue |
| unclassified | Not yet ruled on | nothing; the count is pinned per landing and may only fall within one |

"Accepted, against the guarantee" dates from revision 5 (ruling 3).
Without it the rows marked "Change" above read as "accepted". The families
page's `ignored` is one declared form of it.

"Accepted, against the guarantee" and "unclassified" are states of the
migration, not places to stay: a call is supported or refused (Chris,
2026-12-08). No row is left in either when its landing is done: landing 5
for `run`, `exec`, `put`, `get` and `login` on a unix host, landing 6 for a
named session and an `AppShell`, landing 8 for a container.

The families page (`docs/cli/host/families.md`) already publishes, per
family, what `user=` means on `run`, `exec`, `put` and `get`, from what each
host class declares. It stays the home of the declared summary. The new page
is what the code was seen to do, per scenario and kind of user. A test that
lists every cell where the two disagree, each with its issue, comes with
landing 5, which corrects the declarations; the list starts with unix `put`
and `get`. Landing 1 does not carry it.

A row also says whether the bed has measured it. "Measured" joins a
conformance observation of the same family, term, verb, terminal mode,
option, kind of user and, for a transfer, backend, on a cell whose facts
match the scenario's (the credential's protocols and chain, how the host
elevates and whether it asks). The bed measures the outcome: who the work
was done as, and what they could and could not do. It does not measure the
means, which stays the record's word until a check on a guest can tell one
means from another. A plain command passing on a cell does not measure its
`user=` row, and an nc observation does not measure an scp row on the same
host.

In the first landings the classes are data beside the harness, not product
code. A "cannot" row cites a `Limitation` that already exists; one that
needs a new measurement stays unclassified until the bed has taken it.

## The harness

Shared by both subjects. It adds no product code.

### What it replaces

The public verb is called live and otto's own code runs. The outside world
is replaced beneath otto's code, and never above the real session classes:
`no_terminal_limitation` answers "needs an ssh transport" whenever a session
manager was built with a session factory (`session.py:7369-7383`), so a
harness plugged in there would record its own effect.

| Outside thing | Replaced at |
|---|---|
| ssh | `asyncssh.connect`, beneath otto's one wrapper for it (`connections.py:402`); the connection double supplies the process, the sftp client and port forwards. `asyncssh.scp` is a module function and is replaced by name |
| telnet, console | the telnet library's `open_connection`, beneath otto's wrapper (`telnet.py:189`), which holds otto's own option negotiation, single-client registration and cancel handling and so has to run |
| ftp | the ftp library's client, keeping otto's subclass of it and its passive-data sequence (`transfer/ftp.py:63-97`) |
| nc | its sockets in both directions (it dials at `transfer/nc.py:847` and listens at `2133`) and the routing lookup's UDP socket (`unix_host.py:791-799`) |
| the local host | the event loop's `subprocess_exec` (`process_stop.py:382`), and the signals otto sends afterwards: `os.killpg` on the process's id (`process_stop.py:442-471`) and `os.kill` over a scan of `/proc` (`session.py:5220-5233`), which would otherwise reach a real process group. The local filesystem is real, inside a temporary directory that is new for each call |
| docker | nothing of its own. A container types `docker` commands on its parent, and a container's own shell is the opening command of a channel on the parent's connection (`session.py:5419-5422`); the parent's doubles answer both |
| `login` | file descriptors 0 and 1, which it reads and writes directly (`interact.py:288-324`). A pipe stands in, so the leg where stdin is a terminal (raw mode, window-size signals) is not recorded |
| the lab | a console host finds its console server through the lab (`remote_host.py:903-909`); the scenario supplies that host from explicit data |

Two things of otto's own do not run, and the page says so: the relay program
the local host starts for a terminal session (`session.py:5123`), which the
process double stands in for; and the terminal leg of `login`. Also not
run: `login`'s keyboard reader, which a pipe stands in for; and whatever the
shell model does not implement, where it faults rather than guesses.

Time is virtual in a generation run. otto waits in several places: a switch
of user waits 0.3 s to settle, and one that is not challenged waits 5 s for
a prompt (`login_proxy.py:406`, `456`); closing a line that serves one
client waits 0.2 s for the line to go quiet (`telnet.py:348`); and a command
that meets a prompt otto holds no answer for waits out its 30 s timeout
(`cancel_safe.py:43`), which three of the ssh scenarios do 38 times between
them. So inside the harness the event loop's clock jumps to the next timer
whenever nothing is ready. Every wait runs at its real value and costs no
real time, nothing is shortened, and a timeout fires exactly when the
doubles have nothing more to say. A timeout that expires must belong to a
call otto itself records as timed out; any other is a fault of the harness.
One run on the real clock must give the identical record, and the landing
reports it.

A test proves a generation run creates no socket, starts no process and
sends no signal.

### One shell model

The doubles see lines; the record speaks of steps ("switched to U by
`su -`"). One model of a remote shell turns one into the other. It answers
the handshake and markers, `su`, the `sudo` forms, `sh -c`, `id`, otto's
userland probes, the staging commands of an elevated transfer and `docker
exec`, against explicit state: accounts and the password each accepts per
protocol, who may `sudo` and whether it asks, files with an owner and a
mode, which tools exist. This model is the largest piece of the work.

It is not a shell. It recognises each script otto types by its whole text
and applies that script's effect, guards included, to its state; where its
state is one the script's guards would act on and the model does not
implement, it faults. A line it does not know is a
fault in the harness, ends the call at once and fails generation. So a
change to a script otto types is a change to the model in the same pull
request. That is the model's upkeep and also its use: no script changes
unseen. The library doubles (scp, sftp, ftp) read and write the same file
state, so a transfer that completes has moved bytes the model can check.

The model says what otto asked for and what a host with those facts would
answer. It is not evidence of what a real host does; that is the bed's.

The model's state is the scenario's world facts, written in the scenario's
builder. It is never derived from what otto is expected to do. Each
credential in a scenario has its own password, so a typed secret identifies
the credential that answered; the record names the credential, never the
secret.

### What a record holds

For each scenario and call:

- **outside**: what the doubles were asked, in order. A connection: the
  protocol, the account, a terminal or not. Each step that changes who the
  work is done as, with its exact line where the line is the contract (`su
  -` against `su`), and each undo. Each prompt and the credential that
  answered; the scenario's `passwords` facts say whose each named password
  is, where otto got it (a declared credential, the host's own that no
  credential holds, handed to the call, or typed with nothing giving it)
  and whether the host accepts it, so the page says whose password
  answered without the secret. For a transfer: the backend's calls, the account, each staging,
  landing and `chown` step. For a container: the `docker` line and the
  parent call it arrived on.
- **internal**: what a doubled client cannot see: which session served the
  call (the host's, a named one, or a pooled one and its key), and which
  entry of the parent a container's command took. A session can be closed
  again before the call returns, so these are noted as they happen, by an
  observer that calls the real function once and changes nothing. They are
  kept apart from "outside", because they are bound to private structure
  and move with the restructure.
- **outcome**, one of:
  - refused: otto raised a refusal with nothing asked of the outside world;
  - failed after an attempt: otto raised after the world said no (`su`
    asked for a password there was none of);
  - failed: the call returned a failed result, whole or per file;
  - completed: with the result checked against the model's state (the bytes
    and the owner of a file, the output of a command), not assumed;
  - a harness fault, which fails generation, in the call or in its cleanup.
    A double that is asked for something it does not model, or that raises
    anything but an answer the scenario's world facts call for (a login
    refused, a file denied), writes to a ledger checked after every call,
    because otto catches some
    exceptions and returns them as failed results
    (`transfer/base.py:463-467`, `privilege.py:493-497`).

Random names (markers, staging directories, prompts, session names) are
replaced by stable symbols that keep equality. Concurrent steps are ordered
per channel. Two generation runs must be byte-identical, internal part and
cleanup included.

### Refusals

Recognised by error type and the shape of the message. The site is used only
to tell a refusal from a fault in the harness, since landing 4 moves the
sites. A refusal with nothing asked of the outside world first is one that
needs no device.

The classification table gives each distinct refusal its class. Its key is
the error type and the message with names kept and random parts symbolised,
and, where one message means two things, the scenario's family ("needs an
ssh transport" is raised for a telnet line and for a local host). A refusal
with no entry fails generation; an entry that matches nothing is caught by
a test, not by generation.

A refusal that can only arise from earlier calls stays where it is enforced
and is listed once on the page, by hand, each naming the unit test that
holds it: a session name in use, an application shell already attached, a
stopped container, a hook that re-enters. A container session bound to
another user was on this list; no such refusal exists today, and the page
says so beside the nearest one.

### Under a dry run

Each call is also made under a dry run. The outcome is: declined, which is
what a dry run is for; refused, as live; or "the setup declined and the call
was not reached". A dry `login` returns `None` as a completed live one does,
and `open_session` returns a declined handle, so the outcome is read from
what was asked of the outside world and not from the return value. The page
lists one kind of difference: a call the live code refuses with nothing
asked of the outside world, which a dry run does not refuse.

### How many calls

Not a product of every option. Each verb has a baseline call; each option is
varied alone against it; and a named list of combinations is added, each
with the reason it is there (`sudo` with `user=`; `user=` inside
`as_user()`; `user=` without a terminal; `expects` without a terminal; and
for a transfer as the user with no credential, who is reached through
elevation, each of `mode`, a directory and a relative path, because there a
different party sets the mode, makes the directories and resolves the path).
A transfer onto an existing file another user owns is made as every kind of
user, because what lands is the question per kind.
Every call starts from a freshly built host, except a short named list of
second histories where earlier state changes the answer: `exec` twice,
`put(user="root")` twice, a container's `run` as two users, a handle already
switched.

### What the spike found

A throwaway spike of 2026-12-07 took one host, unix over ssh, through 44
call recipes in two passes: `run` and `exec` as the login and as three other
users (one with a credential of their own, one with a chain, one with none);
`exec` also without a terminal; each once with `sudo`; two calls on one
host; a named handle and its switch; `as_user()`; an `AppShell`; `put` and
`get` over scp, sftp, nc and the shell backend; a container's `exec` on that
parent. It added two recipes over telnet and two on the local host. I ran
both passes again to the same outcomes. It ran no dry run, no `login`, no
call as root, and no `sudo` with `user=`. Nine of the 48 records are harness
faults or guard stops: nc six, the container one, the local host two.

What it establishes is that the real upper layers and session classes run
against doubles. It establishes nothing about a real host, and on telnet
only a `run` as the login and a `run` with a switch.

- **Feasible on ssh and telnet.** The spike replaced otto's two wrappers
  (`ssh_connect`, `open_telnet_connection`) and `asyncssh.scp`, and set no
  session factory. Those wrappers hold some of otto's own code, so the plan
  puts the doubles one level lower, as the table above says.
- **Size.** About 800 lines: 476 for the ssh doubles and the shell model,
  238 for a file model with owners, modes and permission checks and the
  script shapes of two transfer backends, 88 for telnet. As a rough guide a
  new script shape cost about ten lines.
- **A forgiving model lies.** The first pass answered an unknown line with
  success, and 11 of its 38 rows reached their outcome that way. Made
  strict, those rows faulted.
- **The spike's model is still not the model this design asks for.** Its
  sftp double moves no bytes, so five sftp rows report success for nothing.
  It recognises root's cleanup script by its first part and answers with a
  plain recursive delete, where otto's script refuses to descend into
  another user's directory (`elevated_transfer.py:438-459`). It never
  checks the bytes of a fetched file. So of its transfer rows only these are
  evidence: over scp, a `put` as a user with no credential ends with the
  file owned by that user, and a `get` as that user fetches a file only they
  may read. It did not show anyone being denied that file: the rows that
  failed for the login and for another user asked for a different file,
  which was not there.
- **Two holes a strict model still has.** A library double with no effect
  is not an unknown line. And an error raised inside a double came back as
  if otto had refused the call. The outcome rules above close both.
- **A fault must end the call.** A typed line the model does not answer at
  all costs otto's 30 s command timeout.
- **The local host** starts `bash` through the event loop's
  `subprocess_exec`. A double there has to drive otto's own process protocol
  and record signals to the process group. Not built in the spike.
- **nc and a container** need more than the ssh seam: nc its sockets and
  answers to its port and listener scripts, a container answers to `docker`
  commands and to a channel's opening command.
- **Two runs agree on the outside steps and the outcome.** They still differ
  in the internal part, by an application shell's random session name.
  Markers, `sudo` prompt nonces, staging directory names, object addresses
  and nc's random port had to be replaced by symbols, two of them found only
  by comparing runs, so the plan keeps that comparison as a test.
- **Cost.** A call that switches user took 0.3 to 0.6 s, all of it the
  settle wait; every other call 0.00 to 0.02 s. These numbers do not size
  the legs the spike did not build.
- **Which session served a call is half visible from outside.** The doubles
  see a new connection, a new channel on a connection, or a channel used
  before. Whether a channel is the host's own session or a pooled one is not
  visible; `_session` against `_exec_pools` after the call names it, but
  not for a session already closed.
- **`sudo` and scp put eight userland probes on a channel of their own
  first.** The page groups them as one step.
- **Both `sudo` rows return the prompt in the command's output.** That is
  documented as not promised (`docs/command-contracts/index.md:325`).
- **`login` was read and not run.**
- **The `shell` backend is not on a unix host's default transfer menu**, so
  its scenario variant declares it.

What the records show about identity, on a host where `su` asks for a
password and the login may `sudo`:

| User | `run` | `exec` | `put` / `get` |
|---|---|---|---|
| a credential of their own | `su -` on the login's connection, undone after | a new connection as them | scp, sftp and the shell backend: a connection as them |
| a chain through the login | `su -` on the login's connection, undone after | `su -` on a pooled session, kept as them | not run |
| no credential | fails after typing `su -`: it asks and there is no password | the same failure | scp: goes through root. `put`: the login uploads to a private stage, root hands the file over, and the user's own `cat` writes it. `get`: the user copies the file to the stage, root hands it to the login, the login downloads it |

The last row is the kind of gap Chris described: otto has a way to move a
file as a user it has no way to run a command as.

## Two contracts on every session

Chris, 2026-12-09. Both contracts cross every axis the rest of this design
names. A cell that fails one today gets a strict expected failure naming
its issue, as every other break does.

### The frame stays hidden

**What a leak is.** A byte of otto's own scaffolding where a person reads:

- the call's own frame: its start and end lines, by the marker id the
  session used for that call (`__OTTO_<id>_BEGIN__` and its end); the
  statements the frame types around the command; the framed command line
  echoed back; and on a Zephyr frame the `retval` read-back, found by its
  place after the command's output, since the read-back is an ordinary
  integer and the word `retval` alone is not a leak;
- found in the call's value; in any record otto writes at INFO or above, in
  any sink (the console, `console.log`, `verbose.log`); in the command
  output records at any level; or on the person's terminal during `login`.

A DEBUG record of the session's own traffic is not a leak (my call,
below). So "never reaches a person" means at INFO and above, and in the
command output at every level. `LogMode.NEVER` keeps its stronger rule:
nothing of the command, at any level. Capture runs from the session's
opening through its cleanup, with every sink flushed before it is read.

A command's own output that contains `__OTTO_` is output, not a leak, and
must come back exact. Today's check refuses every `__OTTO_`
(`tests/conformance/_framing.py:75-76`), and its control prints a lookalike
and requires the refusal (`tests/conformance/test_exec_contract.py:290-335`).
That changes, as a reviewed difference: the check matches the call's own
markers and statements, and compares the rest with the exact expected
output. Two controls: a session that injects its real scaffolding, which
must be refused; and a command that prints a lookalike, which must pass.

**Where it is checked.** Every call the contracts already make, plus:

| Axis | Values |
|---|---|
| Route | ssh, telnet, console, local; a container's `docker exec` on each parent the suite has |
| Terminal mode | with and without a terminal, where the cell offers both |
| Getting in | the host's own login; a proxied login (the login itself reached through another account); a switch to a user (`user=`, `switch_user`, `as_user()`); `sudo=True`; a user with a credential of their own |
| What runs | `run`, `exec`, a named session, otto's own commands (`run_own`, `exec_own`), an `AppShell`'s `cmd`, `login` |
| Output | none, one line, many lines, a lookalike `__OTTO_..._BEGIN__` line printed by the command itself (it must come back exact) |

The check is one function, shared by the contract and its control. It reads
the value, every record of otto's loggers (as `records_containing` does,
`tests/conformance/_log.py:119`), the console stream and the files the run
wrote. Its control is a session that lets the frame through on purpose, and
must be refused.

### Proxy users in the lab

Chris, 2026-12-09: where a check verifies a proxy user, the lab has one,
declared, "so that we can actually check all this stuff as opposed to just
hope that it works".

Today the unix guests provision a `mysql` service account
(`Vagrantfile:1776-1815`): its shell is `/bin/false`, sshd denies it, it is
reached only by `sudo su -s /bin/bash mysql` from the login, and the
database knows it by socket authentication, so once otto is that user
`mysql -u mysql --pager=cat otto_test` opens the client: `-u` because a
bare `mysql` takes the terminal's login name and is denied, the pager off so
a long result is not held behind `less`
(`tests/e2e/host/test_app_shell_e2e.py:34-40`, `407`). The cell reuses that
launch definition rather than restating it.
otto's built-in proxy types only `su [-] <user>` (`login_proxy.py:260-263`),
which a restricted shell refuses, so that test registers its own proxy,
`sudo-su-shell`, which types `sudo su -s /bin/bash mysql`
(`test_app_shell_e2e.py:368-384`). No lab file declares it
(`tests/_fixtures/lab_data/tech1/lab.jsonnet`). One e2e test builds the
host entry inline (`tests/e2e/host/test_app_shell_e2e.py`), and no
conformance cell uses it.

This is the pattern database administration uses: a service account nobody
logs in as, reached from a person's login by `sudo`, owning the server's
files and talking to it over its socket. So:

- `sudo-su-shell` becomes one shared registration that the lab's project
  loads, not a test's own. The lab file declares, on each guest that
  provisions it, the `mysql` user as a credential after the login's, with
  `proxy` `sudo-su-shell` and `via` the login. The host's own login does not
  change, so no other contract on that host changes. The conformance cells
  and the e2e test read that declaration; the inline entry goes.
- A proxied-login leg: a host whose own login is reached through another
  account, so every call, not only one with `user=`, goes through the proxy.
  It is a leg built from a lab entry, as landing 2 says: `test` reached
  through `vagrant` by `su`, which the guests already allow
  (`Vagrantfile:1717-1719`).
- The `mysql` user is the application-shell cell's user on the bed: the
  `mysql` client, launched as that user through the proxy, with the checks
  under "An application shell works everywhere" and the frame check on
  every one. The identity checks of landing 2 use it as the user reached by
  a declared chain, with a denied case as it.
- Declaring `mysql` takes away landing 2's witness for a user with no
  credential. A second restricted account, `nocred`, is provisioned on the
  Unix hosts with no password and no key, and declared for each host by a
  bare login name. That entry is a key login the server refuses, not a
  user with no credential; see "As built, part 11".
- Each proxy user's checks assert outcome and confinement: `id -un` is the
  user, a file another account owns is not readable, and the work is not
  done as the login or as root.

A guest's provisioning that changes for this is part of the same pull
request as the checks that need it.

### An application shell works everywhere

On every cell, on the host and on a borrowed handle, with no user and with
each kind of user, inside and outside an `as_user()` block. On a borrowed
handle, in each terminal mode the cell offers. On the host, in the mode an
`AppShell` opens today: it has no `terminal` argument
(`app_shell.py:290-297`), and adding one is landing 7, which then adds the
other mode here.

- it launches and a `cmd` returns the application's answer, exact, one line
  and many;
- a prompt it answers through `expects` is answered;
- on a borrowed handle, it exits and the same session runs an exact `run`
  after; a launch that fails raises at once (#1571) and one that times out
  leaves that session usable;
- on the host, the session it opened is closed when it exits and when its
  launch fails or times out, as designed (`app_shell.py:300-308`), and the
  host's next `run` is exact;
- `run` on the same session is locked out while it is attached;
- its user is the one that applies (part 1 of the guarantee);
- the frame stays hidden, as above.

The application depends on the userland:

- unix guests and containers: `sh -i` with a set prompt, as the docker
  tests use; on one cell also `python3`, which prompts only on a terminal
  (#1580); on the `mysql` cell the `mysql` client;
- Zephyr's shell is not POSIX and has no `sh`. The plan names an embedded
  application to drive, or files an issue and the Zephyr cells carry it as
  a tracked gap.

Telnet with a client per session and a console that is one line are
different cells. Telnet runs the whole contract. On a one-line host the
refusal is declared and asserted until landing 8. A container offers no
session without a terminal (`docker_host.py:1222-1239`): that cell asserts
the refusal of opening one, before any `AppShell` is attempted.

### An application shell in a container: another contributor's work

Chris, 2026-12-09: another contributor is taking application-shell
conformance inside a container, so it is not built here, to avoid two
changes to the same tests. What this section says is still the standard
for it: there is one testing standard, not one per pull request. When their
pull request is up, it is read against this list, and the review comments
name the item it misses:

1. The checks are the ones under "An application shell works everywhere",
   all of them, not a container-only subset. A container-only difference is
   a declared fact of the cell with an asserted refusal, not a skipped
   check.
2. They run as conformance cells, from the cell's facts, on each parent the
   suite has (a unix ssh parent; no local parent since the ruling of
   2026-12-12), in each terminal mode the container offers. Not as e2e tests against one leased host
   only.
3. Expectations are read from the cell's facts, never from the product
   function under test (`tests/conformance/_entry.py:9-15`).
4. Every check has its control: a session that breaks it on purpose and
   must be refused.
5. The user: with no user, with the service's declared user, with the
   class default, and with a user named on the call, in part 1's order (the
   call, then the class, then the service, then the image's default). Each
   asserts `id -un` inside the application. For a user who is not root it
   also asserts a denied case, so a check that passes when the work runs as
   root does not count. Where the user is root (an image whose default is
   root, or root asked for), it asserts root exactly and that something only
   root can reach is reached; root has no denied case, as in landing 2.
6. The frame check ("The frame stays hidden") runs on every call.
7. What fails today carries a strict expected failure naming its issue,
   item by item, and the cell stays unpublished until landing 8.
8. The container cells are one definition. If their pull request lands
   first, the frame contract and later landings use its cells. If this
   work's frame contract lands first, it adds the cells and theirs uses
   them. Either way there is no second way of building a container cell.

Where their pull request chooses differently and the choice is better, this
section changes to match, in the same review; the two never disagree.

## Three more contracts, from the open issues

Revision 18, 2026-12-12. The suite already certifies part of each of
these three subjects: the output contract asserts an exact value and
exit code, the timeout and cancel contracts assert that a stopped
command is gone and the host usable, the concurrency contract asserts
that each concurrent answer goes to its caller, and the transfer
contract asserts the round trip's bytes and what a missing directory
gives. The sweep's finding is what they leave out, which is where users
reported most: stimuli that put something other than the command's
output on the line, failures that read as a different failure or as no
failure, and path shapes no transfer item uses. So these are not three
new suites. Each is a named guarantee made of new arms beside the
contracts that exist, on their instruments except where the text says
an instrument is new.

**One rule for all three.** The contract lands first and changes no
product code. A fix lands in its own pull request and is seen red before
it is green. What a known break carries depends on what is known of it:

- **Carries #N.** The break is reproduced and fails every time. On the
  bed the item is a strict expected failure naming the issue, item by
  item and failure by failure; in a unit test it is a strict expected
  failure there; in the behaviour record it is an entry in the record's
  list of breaks. The fix's pull request removes it.
- **Watches #N.** The issue is a failure seen once or rarely (#1962). A
  strict mark would turn the lane red on every run that passes, so the
  item asserts plainly and carries no mark; the issue is named beside it
  so that a red run is filed there with its evidence.
- **Claims #N.** The break was found by reading the code, or reported
  with no cause known, and never reproduced (#1986, #1987, #1284, #2000,
  #1828). The item is written, and its first run decides: red, and it
  becomes "carries"; green, and closing the issue with that run as the
  evidence is proposed to Chris.
- **Waits on #N.** The right outcome is not ruled. No item asserts
  either side until it is.

**Bed rows and double rows.** A row marked "bed" is a conformance item
on every cell whose facts allow it. Each bed arm is a surface of its own
in the support matrix with exactly one control, as the suite's control
discovery requires, and that control plants the fault on the cell it
vouches for. A stimulus whose result depends on timing (where a read
ends, when a job finishes, which of two calls gets there first), or
that needs a fault no guest can be made to produce, is marked "double".
A double row is a unit test under `tests/unit/`, built on the session
and transport doubles landing 1 made for the behaviour record
(`tests/unit/host_record/`). It has no cell and no matrix row, its
control is a second double in the same file that breaks the guarantee
and must be refused, and the page lists it as "checked on a double, not
on a host".

Naming one item and one failure in a bed expected-failure mark needs
support the suite does not have: today's hook marks a whole cell. That
support lands with the first of these pull requests, and landing 2 uses
it rather than building its own.

A pull request already open that fixes one of these (#1721, #1763,
#1830, #1831, #1882, #1919) is not held up. If it lands before its
contract, the contract's pull request adds the item without a mark, and
shows it red once against the commit before the fix.

### A command's answer is its own

Goal 12, tracked in #2030. For every stimulus on `run`, `exec` and a
named session: the value is the exact expected output and the exit code
is the command's. Then a follow-up call returns its own answer and
nothing else. The follow-up is the cell's distinct-answer command from
the suite's vocabulary, with a token new to the call: a `printf` on a
POSIX shell, and on a Zephyr shell an unknown command the shell quotes
back with its own status. For `run` and a named session the follow-up
is on the same session. For `exec` it is the next `exec` on the host.
On an `AppShell`'s `cmd`, which has no exit code, the value alone is
asserted and the follow-up is a second `cmd` of the application's own
distinct statement. The follow-up is what catches an answer left on the
line or taken by the wrong call.

In: the value, the exit code, and which call an answer goes to. Out:
whether stderr is merged, line endings on a terminal, and a login
banner, which the output and terminal contracts own.

| Stimulus | Runs | What is asserted | Issue |
|---|---|---|---|
| A prior `run("set -x")` on the session, then a command; `run` and named sessions only, since `exec` keeps no shell state | bed, shells with `set -x` | The exit code is exact for that command and the next three, no line of otto's own frame is in any value, and the follow-up's token appears in its value. Whether the trace lines the user asked for belong in the value is not ruled, so the value is not compared whole | carries #1906 |
| A session whose shell is already tracing when otto gets it (set through the setup hook) | bed, same cells | The same | claims #1986 |
| `send` of a command, then `expect` of the prompt pattern, three rounds, on a session just opened | bed, every cell with a prompt | Each `expect` returns the text up to the prompt that followed its own `send`; the first does not return the handshake's prompt. `send` and `expect` give no exit code, so none is asserted | carries #1890 |
| `sleep 0 &` then `wait`, on a session with a terminal | double, with bash's and ksh's notice formats | No job-control notice (`[1] 123`, `[1]+ Done`) in that value or the follow-up's; the double delivers the notice both before and after the next command is sent | carries #1668 |
| A command on an embedded shell whose return value is -1 | double, until a bed guest is measured to produce -1 | That it reads as ran and failed, not as never ran. What "ran and failed" looks like there is one of the failure contract's shapes, and the item is written when that is ruled. The page says the bed does not cover it | waits on #1605 |
| `expects` with a numbered backreference: pattern `(a)\1` against output `aa` | bed | The pattern compiles, matches `aa`, and its response is sent once | carries #1683 |
| `expects` with a pattern that can match a lone `_`, against output with no underscore | double, fixing where the read ends | The pattern is not answered by otto's end record | waits on #1682 |
| A command an embedded shell rejects | bed, embedded cells | Already asserted by the output contract's unknown-command case; here it gains the follow-up, which on that shell is itself a rejected command | claims #1987 |
| `sudo=True` where sudo asks a password | bed | `run` and `exec` give the same value. Whether otto's prompt line may be in it waits on #1981; the identity contract goes on asserting what the bed gave, so the two never assert opposite values | waits on #1981 |

An empty batch of commands (#1876) reaches no host. It is a unit test
of `run([])`, `Results.collect([])` and a walk over no hosts, not a
cell contract, and it is written when #1876 is ruled; the open fix
(#1882) raises `ValueError`.

The bed surfaces, each with its one control planted on the cell: an
answer left on the line (the follow-up arm, on every stimulus); a
traced shell; the first `expect`; a backreference in `expects`. The
frame instrument already runs around every item, so a stimulus here
that leaks the frame fails as a leak.

**As built (2026-12-14).** Five bed surfaces, each a module of its own
since their domains differ, and one double. On the bed a surface runs on
one cell per host and term: 23 cells for the follow-up, the 16 with a
POSIX shell for the prior trace and the backreference, the 5 that take a
setup hook for the shell tracing at open, and 25 for `expect` (two more
cells kept because their first read was measured to differ). What the bed
measured, each carried as an expected failure bounded by the exact parts
that fail, so a timeout, a frame marker or a wrong part is never taken
for the known break:

- The follow-up alone passes everywhere, on `run`, `exec`, a named
  session and an application's `cmd`, and on the Zephyr shells after a
  rejected command: #1987 did not reproduce.
- #1906 on every POSIX cell: after `set -x`, calls read as never run or
  return an earlier call's answer and exit code, and otto's begin record
  reaches the console and the logs. The four calls exit with different
  codes, so a code is right only for its own call.
- #1986 on every hooked cell, where it is now carried, not claimed: the
  same lag, with the begin and ready records in the logs.
- #1890 on every cell, Zephyr included: the first `expect` after a `send`
  returns what the handshake left, a waiting prompt on a POSIX shell and
  the end of the handshake's own answer on Zephyr. Later rounds are
  judged only when the first passes.
- #1683 on `run` and `exec`: the pattern does not compile once otto
  wraps it.
- #1668 on the double: a notice printed before otto's begin record or
  after its end record stays out of both values; one printed inside the
  frame reaches the value, with bash's wording and with ksh's.

Not written here: the `sudo` password row, since no bed cell has a sudo
that asks one (it goes with landing 2), and the rows that wait on a
ruling (#1605, #1682, #1981, #1876).

### A failure says what failed

Goal 13, tracked in #2031. Five outcomes: ran and failed; timed out;
connection lost; refused; absent. The guarantee is that each is told
apart from the others, and told the same way on every route, for the
verbs named here: `run`, `exec`, the file verbs (`exists`, `ls`,
`glob`), a container's `exec`, and the three paths of otto's own that
report one of these outcomes (`otto host probe`, the session handshake,
a container step's teardown). `put`, `get`, `login` and an application
shell are not in it yet; the page says so.

**The shapes are not decided here.** Today a lost connection is a result
with an error status and exit code -1 on one route and an exception on
another (#1285, which opens with that question), and -1 also means
"never ran" (#1605). The contract's pull request first writes the
table of what each verb gives today for each outcome (status, exit
code, exception type, the command line's exit code), measured. Chris
rules the one shape per outcome from that table. Until then the only
assertion a row makes about shape is that two routes given the same
fault agree, with today's disagreements carried. Stable refusal codes
are landing 6's; until then two refusals are told apart by their
exception type and the means or credential the message names. The
programming-interface issues that touch the same shapes (#1965, #1996)
are read with that table and stay on their own track.

| Stimulus | Runs | What is asserted | Issue |
|---|---|---|---|
| The transport raises mid-command: connection reset, timed out, host unreachable, and ssh's own disconnect | double: a transport that raises each | `run` and `exec` report the same outcome, on each route. What the next call does (reconnect, a new session, a named session reported closed, a bounded failure while the route is down) is written when Chris rules it | claims #1284, carries #1285 |
| A 4,000-character `exec` on the BusyBox ssh cell | bed, that cell | The command's own result, not a lost connection | carries #1223 |
| `exists`, `ls` and `glob` on a session that times out, and on one that has died | double | None answers absent or an empty list. Whether they raise, as the open fix (#1721) has it, is part of the shape ruling | carries #1669 |
| A user whose credential the host refuses, with `sudo=True` and with `user=` | the behaviour record (`unix-ssh-login-is-root`, `unix-ssh-su-only`); bed with landing 2's users | A refusal naming the credential, with no wait for the command's timeout between the refused step and the refusal: in the record, no call follows the refused one | carries #1852 |
| A user for whom no means exists, beside one whose means is refused | the same | Two refusals, different in type and in what they name | carries #1834 |
| `otto host probe` on a host whose login outlasts the login's own timeout | double: a login that never answers | The probe's row reports the login's timeout, and the probe returns before the survey's budget ends, on the double's clock | carries #1341 |
| The session handshake's liveness probe, when its write blocks | double: a transport whose write never returns | The write ends at the deadline the read has | claims #2000 |
| A command that times out or is cancelled, in a container | bed, the container cells | Already asserted on a host by the timeout and cancel contracts; here it gains the container: a witness process inside the container is gone before the follow-up. The fix is landing 8's, and the mark stays until then | carries #1200 |
| `otto test` interrupted during a container step, with the parent's session closed first by the loop's sweep | double: a parent session closed before teardown | The teardown reads the dead session as no answer, not as a refused staging root | carries #1893 |

#1717 is a unit test's rare failure (`tests/unit/host/test_exec_frame.py`),
not a break of this contract. It gets no new item, and nightly's repeat
lane is where it is watched.

A lost connection on the bed is not in this contract. The chaos lane
already drops ssh on the link between two guests with an impairment
that expires by itself (`tests/e2e/chaos/test_connection_drop.py`), and
refuses to cut the login port of a guest with one interface. A bed arm
would be that one ssh cut on that one hop. Whether it joins the
conformance lane or stays in the chaos lane, which is outside the
release path, is Chris's; until then the page says a lost connection is
checked on a double.

The two bed rows are surfaces of their own, each with its one control:
the long `exec` (a control that reports the lost connection it must
not), and the container stop (a control that leaves the witness
running).

**As built, the doubles (2026-12-17).** Every row that runs on a double
or reads the behaviour record, with no change to otto: each break is
carried as a strict expected failure naming its issue, and the support
page lists the rows in a table of what is checked on a double. The two
bed rows (#1223, #1200) follow in a pull request of their own. Measured
on Python 3.10 to 3.15:

- `run` and `exec` agree on every kind of drop. The kinds do not agree
  with each other: reset, end of stream, broken pipe and asyncssh's
  `ConnectionLost` return an error result with exit code -1, while host
  unreachable and asyncssh's other disconnects raise. #1284 and #2000
  are carried, not claimed, since their fixes wait on the shape ruling.
- A drop that times out depends on the interpreter: 3.10 raises
  `TimeoutError`, and 3.11 and later report the command's own timeout,
  since the two timeouts are one class there (#2190).
- `exec_or_unreachable` and the command line's exit code split the same
  way (#1285): a returned drop comes back as a failed result and exits
  255, a raised one is `HostUnreachableError` and exits 1.
- `exists`, `ls` and `glob` answer absent or empty for a returned drop
  and for a timeout (#1669). `read_file`, which the row did not name,
  raises `FileNotFoundError` for both (#2191), and is in the row now.
- The record gains a break kind for #1852, on 19 rows: a refused `sudo`
  or `su` credential after which the call waits out its timeout or goes
  on at the refused switch. A refused ssh login stays in its own kind.
- Naming the credential is not met on 48 recorded rows: 36 where a
  refused root password reads as an unsupported host (#2194), and 12
  where a switch to the session's own account ends the session (#2193).
- #1834, #1341, #2000 and #1893 reproduce as their issues say.

Not written: what the next call does after a lost connection, and one
shape per outcome. Both wait on the ruling this table is for.

**As built, the bed rows (2026-12-18).** Two surfaces, each a module of
its own with its one control, both issued through `exec`.

- The long `exec` runs on the BusyBox ssh cell on the bed and on every
  cell that runs on the runner. #1223 no longer has the shape its issue
  gives: `exec` now runs on a pooled shell session, and a 4,000-character
  command is refused before anything is sent, with
  `UnsupportedOnUserlandError` naming the 4,095 characters a terminal
  delivers intact. The follow-up answers, and OpenSSH takes 9,000
  characters. The refusal is carried as the known break, bounded to that
  one refusal, until Chris rules whether it is the answer for this
  device or the command should still run.
- The container stop runs only on the bed's two containers, so its
  module is bed-only. #1200 reproduces on both, for a timeout and for a
  cancellation: the command reads as running 0, 2 and 5 seconds after
  the call returns. The witness is read outside the judged parts, so a
  missing witness or a failed observation is an instrument fault. The
  control disables the parent session's stop, since a container's `exec`
  has no stop of its own, and a finished witness must read stopped.

A sampled bed draw can hold no cell of a domain this narrow, which
aborts a by-hand sampled bed run (#2207); the gated lanes draw every
cell, and a sampled draw without the bed always holds one of the long
`exec`'s cells.

### A path means the same on every transfer

Goal 14, tracked in #2032. New arms beside the transfer contract. A
cell has one transfer backend, so "every backend" means every drawn
cell: each path shape runs on every drawn cell of one element per host
family, which is every backend that family has (`scp`, `sftp`, `ftp`,
`nc` and `shell` on unix; `console` on an embedded host; the local
copy), and on one cell of each other element. `tftp` is left out until
it is built. First with no user and then, with landing 2, with `user=`.
On container cells, and on hosts with no account database, the `~` row
is landing 8's, as part 4 says.

In: where on the remote side a path names, and that the bytes there are
the source's. Out: local-side paths beyond `~`, recursion, links, and
the landed mode and owner, which the transfer contract and landing 2's
files-and-owners checks own.

A round trip can pass with both halves wrong in the same way, so each
half is checked alone, by a new instrument. A new vocabulary field gives
the cell's file-checksum command: `md5sum <path>` on unix, and on a
Zephyr shell `fs read <path>` decoded by the suite's own decoder, never
otto's. For a `put`, the landed file is read on the host by that
command and compared with the source's checksum. For a `get`, the
source is placed on the host by a command (`printf` on unix, `fs write`
on Zephyr) and the local file's checksum compared with it. On an
embedded cell the read is the same shell command the console backend's
own `get` uses, so there the halves are independent of otto's decoder
only, and the page says so. The instrument's control: a byte changed on
the host by a command after the put must be refused, and a source
changed after it was placed must be refused on get.

| Path shape | What is asserted | Issue |
|---|---|---|
| Relative, on put and on get, on unix | As part 4 rules. With no `default_dest_dir`: the put lands in the user's home and the get reads from it. With one set: the put lands under it and the get still reads from the home, which is ruled and is not a failure | none; #1835's first example is the ruled case |
| Relative, on an embedded host with a mount | Part 4 has no rule for it: today the put writes under the mount and the get asks for a bare name. The item is written when Chris rules | waits on #1835 |
| `~/` in a remote path | The home of the user the transfer is for, resolved by otto before the backend (part 4). `~name` is refused before any byte moves, as part 4 has it until it is ruled otherwise | carries #1722 on the backends the first run shows doing otherwise; no mark elsewhere |
| A pattern in a `get`'s source | Part 4 says nothing of patterns. The open fix (#1830) also makes `~name` a home, which waits on the same ruling | waits on #1722 |
| A space, and a `;`, in a remote name, on put and on get | One file of exactly that name; no file of either half; a canary file the text after `;` would create does not exist. A `;` is asserted on the unix backends that reach a shell; a space on every backend | carries #1671 on get |
| A space in a path on an embedded filesystem | The file named, not another | carries #1907 |
| Two sources with the same name in one batch, put and get, `concurrent` on and off | The later entry, in batch order, does not report success, and the earlier file's bytes are not replaced. Whether the earlier entry is refused too, as #1670 asks, is Chris's | carries #1670 |
| A remote destination that exists on the machine running otto and is not readable there (`/root/`), through `otto host put` | The transfer is attempted; the local filesystem's answer about a remote path refuses nothing | carries #1635 |
| A missing directory | Already asserted by the transfer contract, which accepts a refusal or the file inside it and never a file at the directory's path; here it gains the cells above and `user=`. Which of the two it should be is #1805's open ruling | waits on #1805 |
| `user="root"` on a host that has only telnet (the BusyBox telnet cell) | Owned by landing 2's identity checks; named here so the path contract does not repeat it | carries #1790 |
| Every put and get above | The half-by-half checksum | watches #1962 |

The surfaces, each with its one control planted on the cell: the
checksum instrument (above); a relative path (a file placed in the
access account's home instead); a name with a space (a file of half the
name); a `;` (the canary created); two sources with one name (the
earlier file replaced by a command). The #1635 row is a unit test of
the command line, since it never reaches a host.

**As built, with no user (2026-12-13).** Six surfaces, not five: `~` is a
surface of its own, since a surface is one contract and the `~` row shares
none with the relative one. Its control hands the refusal judge a named
home that landed. The domain is 27 bed cells: every cell of `test2` (the
unix guest with the most, 11, its console cells included), every cell of
`bb1350`, one Zephyr guest's cell, and one cell of each other element.
The three home surfaces (relative, `~`, `;`) run on the unix cells of
those. `~` on the local host is not in this pull request: a put there
writes into the working directory of whoever runs the suite. What the bed
measured, each carried as an expected failure bounded by the exact parts
that fail:

- #1670 on every backend, Zephyr's console included: two same-named
  sources both report success and one file is left; under
  `concurrent=True` it sometimes holds neither source's bytes.
- #1671 on scp's `get`: a spaced name is split, and the text after a `;`
  runs on the host.
- #1722: `~` reaches the home only over ftp and on scp's `get`; with
  `default_dest_dir` set, ftp joins `~` onto it; no backend refuses
  `~name`, and each takes it as a directory of that name.
- #1907 on a Zephyr console: a put of a spaced name reports success and
  lands an empty file named by the first half; the get reports success
  with an empty file.
- #1635 on the command line, for `put`'s destination and for `get`'s
  source.

The bed has no ftp server whose view differs from the host's, so the
contract passes on ftp with no mapping between the two (#2062); the cell
that shows it is #2063.

### What two existing subjects take in

**A session's life** (landings 6 and 8). These four are binding on
landing 6's own addition to this document. Added to its session
contract: a `close()` beside an open in flight leaves no session open
and unregistered (#1704, on a double that fixes the order); a user's
session cannot take a name otto keeps for itself (#1706); on a console
whose shell outlives the session, a close undoes every proxy hop and
unscoped switch it made (#1388); a cancel during `as_user()`'s entry
leaves the session as it was (#1696, on a double). The single-client
console (#1802, #1980) is already there.

**Every verb on every kind of host** (ruling 8). `login` on the local
host and on an embedded host (#1836, #1837) was in no landing. It is
added to landing 7's list, for Chris to order with the other gaps.

Two `login` defects share the terminal capture the frame contract's
second pull request builds, but are not frame leaks: a clean error and
a clean prompt under the wrong user hold no scaffolding. Each is
asserted on that capture, apart from the frame. A `login` to a
container opens a shell that answers a command (claims #1828): in the
second pull request this is the `login` item's own round trip on the
container cells, which fails naming the runtime's refusal when the
terminal holds it. Its first bed run was green on both cells, so the
claim is not reproduced there; the issue stays open for Chris, since
the reporting user's image and runtime are not the bed's. After leaving a `login` reached by
`su`, the terminal reaches end of file and otto exits 0, rather than
dropping to the login's user (carries #1995); it needs a cell that
reaches its user by `su` from a login that is not root, which landing 2
measures, so it lands with landing 2's `login` checks.

One application inside another (#1999) and an embedded application
(#2020) stay with "An application shell works everywhere".

**A container is on a remote host.** Chris, 2026-12-12: a container host
inherits from `RemoteHost`, because containers are supported only on a
remote host (#1944). So the container cells the second pull request
builds are on unix ssh parents only. The earlier text that asked for a
cell on the local parent too (Chris, 2026-12-09, before this ruling) is
amended where it stands; landing 1's record keeps its local-parent
scenario, because the record shows what the code does today. Landing
8's "containers on any parent" means a remote parent reached by ssh,
telnet or a console, each where the suite has a cell. No cell is built
on the local parent. What a container declared on the local host
becomes (a refusal, or support kept and unpublished) is not ruled; it
is Chris's, it is settled in landing 8's addition, and a refusal of
what works today is a row in "Breaking changes".

### Where they land

| Order | What | Why there |
|---|---|---|
| 1 | The frame contract's second pull request: the `login` terminal capture and the container cells | Already ordered; the #1828 assertion and the container stop row (#1200) need its cells |
| 2 | A path means the same on every transfer, with no user | The transfer contract and its cells exist, so the contract is in place when the open transfer fixes (#1721, #1830) are reviewed; none waits for it. It brings the item-by-item expected-failure support |
| 3 | A command's answer is its own | It reuses the frame instrument and touches no identity code |
| 4 | A failure says what failed: the double rows, the long `exec` and the container stop | Nothing in them needs landing 2 |
| with landing 2 | The path contract with `user=`; the failure contract's two refusal rows on the bed | Landing 2 builds the users and the files-and-owners fixture |
| landing 6 | The session additions | The session contract is built there |

None of them waits for landing 4 or 5: a contract that is green before
the planner moves the code and green after it is the check that the
move changed nothing (goal 4).

**What this costs.** (Before the path contracts; with them the lane
took up to 2,311 s on a quiet machine and the ceiling is 2,550 s by the
Makefile's rule.) The bed lane's slowest measured run is 2,083 s
under a 2,250 s ceiling, so by the Makefile's rule a bed addition of
any size may raise the ceiling, and Chris sees each rise with its
measurement. (The second frame pull request did not: with the `login`
contract and the container cells the lane measured 1,737 s and
1,689 s.) Double rows cost the bed nothing. The command rows on the
bed are one command and one follow-up per cell. The path rows are the
expensive ones: eight shapes by put and get by the cells named above,
and again with a user. The plan estimates them from the transfer
contract's measured time per item before the pull request is opened,
and each pull request brings its measured lane time.

Issues the sweep left outside conformance, each on its own track: the
shape of the programming interface (#1996, #1991, #1965), the log verbs
(#1997, #1992, #1844), netcat's internals (#1352, #1324, #1318), a
custom command frame on a restricted console (#1448, whose question is
whether it is planned at all), and features (#1845, #1214, #1688,
#1329). The two "decided twice" issues (#1697, #1784) are goal 4's
subject and belong to landings 4 and 5; #1784 has an open fix (#1831).

## Landing 1 — identity: the record and the page

### Scenarios

Each has a stable id and a builder. The list is finite by choice.

- unix over ssh; the same with a proxied login; with a session setup hook;
- unix over telnet; unix over a console;
- the local host; embedded over telnet (a device has no users: its rows are
  refusals);
- a container on a unix ssh parent and on a local parent (the record
  shows what the code does today; no conformance cell is built on the
  local parent, see "A container is on a remote host").

Kinds of user, where the family has them: the login; a user with a
credential of their own; the same user with a credential scoped to telnet
only, on an ssh host (#1790); a user whose credential declares a chain
through the login; one whose chain has two hops; a user with no credential;
root with no credential; root with a credential the host accepts; root with
a credential the host refuses. For a container: a user named on the call,
the service's declared user, and neither. One scenario's credentials are
ordered so that a transfer protocol's first credential is not the term's.

World facts varied on the unix ssh scenario only: `sudo` asks for a
password, with each of its two forms declared and with the form probed;
`sudo` does not ask;
`su`; neither; and the login's credential with and without a password. One
scenario's login is root.

One scenario registers a login proxy of its own that reads the password of
the account it goes through, because the session code and the `login` bridge
hand it different credentials (`session.py:7643-7649` against
`interact.py:729-731`) and the built-in `su` cannot show that.

Left out, and said so on the page: a user the host does not have (the call
fails after the attempt); other shell dialects than the default;
the local host off POSIX; a console host with no login; one login with two
passwords for two protocols; a host reached through a hop (it changes the
connection, not who the work is done as); a built-in `su` with its
parameters changed
(`login_shell`, the prompt policy); a `sudo` that remembers an earlier
password; conditions on a container's parent beyond its kind; `put` and
`get` on the local host and on a container (no transfer there has a
stand-in); `sudo` asking again after a wrong password: the stand-in ends
`sudo` at the first wrong answer, where real `sudo` asks up to three times.

### Calls

| Verb | Varied |
|---|---|
| `run`, `exec` | `user`: none and each kind. `sudo`: off, on. `terminal`: unset, false. Inside `as_user()`: no; a user with a credential of their own; the chain user; the chain user with a `password`; a user with no credential with a `password` |
| a named handle | `switch_user` and `as_user` to each kind, with and without `password`; `switch_user` with no user, which is root |
| `AppShell` | on the host and on a handle. `user`: none, the class default, each kind. On every scenario, the container ones included |
| `put`, `get` | on each transfer backend the host is built with. `user`: none and each kind. `mode`: unset, set. One file, a file onto an existing file another user owns, a file by a relative path with and without `default_dest_dir`, a file by a `~/` path on the remote side and on the local side, a bare `~` as a `put`'s destination, a directory by a `~/` path, and a directory with a nested file. Inside `as_user()`. Two files with `concurrent` on, on nc only |
| `login` | `user`: none and each kind. Inside `as_user()`, with no `--user` |

Each step the record writes notes whether a byte of the frame reached the
value or a record at INFO or above ("Two contracts on every session"). The
person's terminal during `login` is not in the record, which replaces it
with a pipe; that check is the bed's. The record runs every scenario, the proxied ones
included, so it shows where the frame leaks before the bed does.

The transfer backend is part of how a host is built, not an option of the
call, so each backend is a scenario variant. A keyword a verb does not have
is recorded as "no such option" and no call is made.

### The page

`scripts/render_identity_page.py` writes it from the record:
`docs/cli/host/users.md` (the promise and a summary per kind of host), one
page per kind of host under `docs/cli/host/users/` holding every cell, and
`docs/cli/host/users/breaks.md` (the breaks and the refusals). The pages
are committed and pinned by a byte-for-byte test.
`scripts/render_support_matrix.py` adds only the link sentence on the
families page.

A summary table per kind of host leads, for its plain scenario: a row is a
kind of user, the columns are the verbs (`run`, `exec`, a handle's switch,
`AppShell`, `put`, `get`, `login`), and a cell is a verdict: whose the work
was, or a class with its link. Each kind of host's page has a section per
kind of user, with the rows that are not a named user beside it (none
named, `sudo`, `sudo` with `user=`, inside `as_user()`), and a row per call
saying the means in order and which scenarios it holds for. Identical rows
are grouped.

It is a table of means, and it does not empty: landing 5 makes each row
consistent with the guarantee. Beside it the page lists the cells that break
the guarantee today, each with its issue; that list is what empties. Each break also states how
its calls end once it is fixed: the same result by another way, a different
result, working, refused by a refusal naming what is missing, failing at
the host's refusal of the user's own login, or failing at the host's denial
of the write.

A cell says what otto asked for. It cannot say the work was done as the
user: only the bed can, and each cell carries its bed mark once one exists.
Until landing 2 the page says, once, that none is measured.

The page is a new user page, so it gets the findability study.

The page's promise and its list of what is left out are taken from this
document, and `tests/unit/docs/test_identity_page.py` holds them to it: the
sentences under "What `user=` guarantees" that the promise restates, the
list after "Left out, and said so on the page:", and the sentence beginning
"Two things of otto's own do not run". Rewording one of those here changes
the page, and the test says which.

Landing 1 adds: the doubles and the shell model, the harness, the record,
the classification table, the reading of the record against the guarantee,
the page and its pages per kind of host. It deletes nothing.

Its size was estimated from the spike at three to four thousand lines
beside the tests, none in the package; what it measured is under "What
this costs". The spike's 800 lines
covered one host, two of five transfer backends, and none of ftp, nc,
`login`, the local host, a console or a container. The spike's raw record
was 318 KB for 48 calls, too much to commit at that rate, so steps are named
and identical rows are stored once; the plan sets a budget for the record's
size and for the time a generation run takes, and a test holds both.

## Landing 2 — identity: the contract on the bed

One contract over every cell, verb and kind of user the cell's facts
declare. What passes today is asserted. What fails today carries a strict
expected failure naming its issue.

Each check is its own test item: one verb, one kind of user, one case. The
suite's expected-failure hook marks a whole cell today and accepts any
failure (`tests/conformance/conftest.py:309-330`). This landing extends it
to mark one item and to name the failure it expects, so that fixing one
break turns one item red, and a different failure is not taken for the
expected one.

**The checks.** For a user who is not root, each has a case that must work
and a case that must be denied, because a check with only the first passes
when the work is done as root and when `user=` is ignored.

- `run`, `exec`, a handle after `switch_user`: `id -un` is the user, on a
  cell whose login is someone else. And a file another account owns, which
  root could read, is not readable.
- `put`: the file lands in a directory only the user may write, owned by
  them, byte-exact. A put onto an existing file that another account owns
  and the user may write keeps that owner. And a put into a directory the
  user may not write, or onto a file they may not write, fails and changes
  nothing there.
- `get`: a file only the user may read is fetched byte-exact. And a file
  another account owns, which root could read, is not fetched and nothing is
  written locally.
- root, from a login that is not root: something only root can reach is
  reached. Root has no denied case.
- `sudo=True` with a user U: `id -un` is root, and on a guest that elevates
  by `sudo`, `SUDO_USER` is U; and it fails on a guest where U may not
  elevate. Where the check needs `sudo` to ask, it runs on the guest that
  asks every time, or clears the remembered password first.
- No user named, on a proxied login: every check above, as the login.
- `login`, with no user, with `--user` for each kind, and inside
  `as_user()` with none: `id -un` typed at
  the prompt is the user, and a file another account owns, which root could
  read, is not readable. It is driven through a pty, as the bed's `login`
  tests are today (`tests/e2e/host/_pty_driver.py`).

Every `put` and `get` check runs on each transfer backend the cells are
built with. So a command carrier (nc, the shell backend) and a native
carrier (scp, sftp, ftp) meet one assertion about owner, mode and denial,
with a user named and on a proxied login with none.
The plan lists any backend that has no cell, and adds the cell or names the
gap.

Added for the placement contract and for part 1 of the guarantee:

- A `put` as the access account itself, onto a file another account owns in
  a directory the user may write. The file keeps its owner where the user
  may write it, and the put fails where they may not. By reading the code
  (`transfer/shell.py:1583-1595`, `1662`) the shell backend's move fails
  this check; the first run says.
- A `put` onto a link, and a `put` as root onto a file another account owns,
  on a cell where root logs in and on one where it is reached by elevation.
  What each backend does is asserted as it is today and shown on the page;
  part 4 says what is still to be ruled.
- A `put` that is interrupted onto a file another account owns, and a `put`
  onto a program that is running: what each backend leaves is asserted as
  it is today and shown on the page.
- A `put` and a `get` by a relative path, as a named user, on a host with no
  `default_dest_dir`: the user's home.
- A `put` and a `get` by a `~/` path, on every backend, ftp included: with
  no user named the file is in the login's home, as a named user in that
  user's home, as `user="root"` in root's home, inside `as_user()` in the
  block's user's home, and on a proxied login in the login's own home, not
  the via account's. For a `get`'s source, and for a `put`'s destination
  on a host with no `default_dest_dir`, it is the same file the relative
  path names; with `default_dest_dir` set, the relative one is under it
  and the `~/` one is still in the home. A backend that differs today
  carries a strict expected failure naming its issue.
- A bare `~` as a `put`'s destination: the file lands in the home. A
  directory by a `~/` path, both ways: the whole tree is under the home.
  `~/~`: a file named `~` in the home. `~name/a`: refused before any byte
  moves, on every backend.
- The local side's `~/` with a reservation holder set (`--holder` another
  name), and on the local host with a user named and inside `as_user()`:
  each is otto's own account's home. A test that runs otto with `HOME`
  pointed elsewhere checks that the account database, not `$HOME`, is read.
- `~/` as the lab's `mysql` proxy user ("Proxy users in the lab"): the
  file lands in the home the account database names for `mysql`, and
  nothing is written under the access account's home. Once over the
  declared `sudo-su-shell` proxy, and once over a proxy that keeps the
  access account's `HOME` (`su -m`, or a registered proxy that sets `HOME`
  to the via account's), so a result read from `$HOME` is caught. The same
  on a proxied-login leg with no user named, for the login's own home, and
  over a chain of two hops, for the last account's home.
- A `~` the rule cannot answer: a proxied session whose identity probe
  answered empty, and an account whose home does not exist. Each is
  refused before any byte moves, and nothing lands in the access account's
  home.
- Several files in flight inside `as_user()`: every one is the block's
  user's.
- No user named, on the leg whose transfer protocol has a credential of its
  own: the file is the host's login's. An expected failure today.
- Over ftp, with the ftp account another one than the user: the file is the
  user's. And where the bed has an ftp server whose paths are not the
  shell's: with the mapping given the file is placed as the user, and with
  none the transfer is refused before the payload is carried. The plan says
  whether the bed has one.
- Two pieces of work on one host at once, one of them inside `as_user()`:
  each is the user the seams addition says it is.

The files, directories, owners and modes the checks rely on are put in place
and verified by a fixture that does not use `user=`, and the fixture proves
root can read what the denied case denies, so a denial is about identity and
not about a missing file.

**Per verb.** The kinds of user are driven where the verb has them: a user
with a credential of their own and a chain user on all four verbs; a user
with no credential on all four; every kind on `login`; root on all four, by
its own login where the cell's facts say it may log in and by elevation
where they say it may not. An expected failure is attached from the cell's facts, not from the
kind of user: a command as a user with no credential is expected to fail on
a cell where `su` to them is challenged and the login may elevate, and to
pass on a cell whose login is root.

**Outside this contract:** `AppShell` (its frame check comes with the
frame contract, ahead of this landing; the rest of its contract is landing
6); containers (their cells come with the frame contract, unpublished, and
this landing's identity contract does not run on them; a container's
identity rows have the record and their issues until landing 8). The one
exception is the container application-shell work of another contributor:
its own identity checks (item 5 of "An application shell in a container")
may land on container cells before this landing or after it.

**What the bed needs.** No new guest.

- Legs built from a lab entry, as the hooked leg is
  (`tests/conformance/_entry.py:194-202`, `_bed.py:549-565`): one whose
  login is proxied, and one whose second user is reached only through a
  chain. The host's first credential in the shared lab file is not
  changed, since a proxied first credential would change every contract on
  that host. Proxy users are added after it ("Proxy users in the lab").
- The guests already have two accounts to use beside the login, `vagrant`.
  `test` has a password and may log in, so the proxied leg's login is `test`
  reached through `vagrant` by `su`. `mysql` may not log in over ssh and has a restricted shell
  (`Vagrantfile:1778-1784`), so a plain `su` does not reach it and going
  through root does. Declared as a proxy user it is the chain witness; the
  witness for a user with no credential (part 2) is the second restricted
  account of "Proxy users in the lab".
- A cell's facts about its second user become a list of targets, each with
  how it is reached. Today they are one user and two booleans
  (`tests/conformance/_resolved.py:138-161`), and the reader skips any
  credential that names a proxy (`_entry.py:356`).
- The two `sudo` constants become facts read per cell and per user (#1807):
  `test` asks for a password on `test1` and `test3`, and may not `sudo` on
  `test2`.
- `user=` arms in the transfer contract.
- A leg whose transfer protocol has a credential of its own for another
  account than the term's, so that the access account and the user differ
  with no proxy in between. Every `put` and `get` check runs on it with the
  user named.
- The fixture above.
- To be measured in the plan, not assumed: a cell where root's ssh login is
  refused and elevation works, and a `su`-elevation cell whose login is not
  root.

Each addition is measured on the bed first. The lane had about 150 s under
its watchdog on its last run, so the pull request brings the measurement and
Chris rules on the new ceiling then.

**The leak is fixed first** (Chris, 2026-12-09). #1888, with its test
seen red first on a proxied login and on a switch to a proxy user, lands
before any further conformance change here. Then the frame contract, the
lab's proxy users, the proxied-login cell and the container cells (or
the other contributor's container cells, if theirs land first; see "An
application shell in a container"), in their own pull request ahead of the
rest of landing 2. They need neither record.

Landing 2 adds the legs, the per-item marks, the fixture and the checks. It
deletes the two `sudo` constants.

**As built, part 1: commands (2026-12-18).** One surface,
`identity-command`, issued through `run` and `exec` on every cell and on
the proxied leg. `put`, `get`, `login`, the chain leg and the leg whose
transfer protocol has its own credential are later parts.

- One test item per cell and entry, judged in named parts (the user, the
  road, the case), not one item per case. A strict expected failure is
  declared per part, so fixing one break turns one part red and another
  failure is not absorbed; an item per case would open a session for
  each. The whole-cell hook is deleted.
- A cell states its login and a list of targets, each with how it is
  reached and its whole `sudo` fact. The frame contract reads the same
  list, which gives its proxy users the `as_user()` road they lacked.
- The fixture places a file as root through a setup session on the base
  cell's login, because the proxied legs of `test2` and `test4` log in as
  an account that may not elevate. It proves owner, mode and root's read
  before a check runs, and a removal that leaves the file is a failure.
- A denial is the reader's own failure: the call completed, with `cat`'s
  status 1 and its `Permission denied` line, and the token absent. Then
  the same call reads the token once the file is mode 644.
- Which file a target is denied is chosen so that the identity a broken
  road would run as is not also denied: the login's file for a named user,
  the base login's for the proxied leg's own login, and a second file
  owned by the via account for a proxy user on that leg. A third account
  would be denied the same file; the who-am-I answer on the same road is
  what tells it from the target.
- `user="root"` is not the road `sudo=True` is. The unix guests declare
  no password for root, so otto refuses the call with `LoginProxyError`
  rather than answer `su`'s prompt. That refusal is asserted as designed.
  What follows it is a defect: a `run`, and an `exec` on the serial
  console, leave the session at the prompt and the next command times
  out, or is reported as never run (#2211). The follow-up is the
  surface's one expected failure, and the item logs the console out
  again afterwards.
- `sudo=True` with the second user's name runs as root with that user as
  `SUDO_USER` on `test1` and `test3`, and is refused on `test2` and
  `test4`. `test1`'s `sudo` keeps its timestamp, so the item runs
  `sudo -k` as the account before a `run` whose prompt line is judged.
  The options contract left that arm out on the bed, saying the suite
  could not answer a second user's password. It now runs it, and its
  refusal, from the same expectation.
- A cell that runs on the runner proves only which user a command runs
  as: its second user and root are stand-ins that change that answer
  alone.
- Checked on no device: `user="root"` on a host that declares a password
  for root. The unix guests declare none, the BusyBox guests log in as
  root, and the runner's root is a stand-in. A BusyBox guest has no
  second user, so only its own login is checked there. The named handle
  is checked through `run`, and not on the single-client console.
- Not measured in this part: a cell where root's ssh login is refused
  and elevation works, and a `su`-elevation cell whose login is not
  root. The unix guests elevate by `sudo` and declare no root login, so
  the bed has neither today; both stay open for the part that needs
  them. Two pieces of work on one host at once wait on the seams.
- The lane's pytest run took 2,481 s with this part folded in, and its ceiling went
  from 2,550 s to 2,700 s (Chris, 2026-12-18); tightening its durations
  is #2214, after the conformance work.

**As built, part 3: transfers (2026-12-20).** One surface,
`identity-transfer`, bed only, for `put` and `get` with `user=` over
`scp`, `sftp` and `nc` on the unix guests. Part 2 was `login`. The chain
leg, the leg whose transfer protocol has its own credential, links,
interrupted puts and running programs are later parts.

- One item per cell, judged in named parts: a named user's put lands in
  a directory only that user may write and is theirs; a put onto another
  account's mode-666 file changes the bytes and keeps owner and mode; a
  put into a closed directory or onto a closed file, and a get of a
  closed file, fail and change nothing on the host or locally. Root
  reaches a root-only place. The login, naming no user, is judged the
  same way on another account's file.
- A denial has to be a permission denial. The failure is judged by what
  its route's message carries (the destination path, the userland's
  `Permission denied`, or the shape of `nc`'s listener failure), the
  place is compared before and after (owner, mode, entries, every
  file's bytes), and then the place is opened and the same transfer is
  repeated and judged byte-exact.
- An error that is not the owed refusal fails the item plainly; it is
  never a part's answer, so an expected failure cannot absorb it.
- The proxied leg is asked inside the base cell's item, with no user
  named: the work is owed to the proxied login. On `scp` and `sftp` it
  runs as the account connected as instead (#2275): five parts, one
  strict expected failure, on those 16 cells. Over `nc` it holds.
- On the serial console a user otto would sign in as is refused with
  `ConsoleError`, and that refusal is what is asserted.
- Checked on no device: `ftp` (otto refuses `user=` over it; whose file
  an `ftp` transfer leaves waits on the part for a transfer with its own
  credential), the `shell` transfer with a second user (only BusyBox
  guests carry it and they log in as root), and root on a console that
  declares root's credential.
- The fixture creates each file and directory exclusively and arms its
  removal only for what it created; a creation that answers ambiguously
  raises and names the path it may have left.
- The module takes about 220 s on its own at three workers. The lane's
  ceiling went from 2,850 s to 3,150 s by the Makefile's step, taken
  from the last measured lane (2,629 s) plus this module.

**As built, part 4: the chain (2026-12-20).** No new surface. The lab's
`mysql` proxy user was already a target of the command, login and transfer
contracts on every base cell, and of the command contract on the proxied
leg. This part asks what was left: the users named on the proxied leg in
the transfer contract, and a login two hops deep.

- A second leg, `chained`: the same lab entry with `test` reached from
  `vagrant` through `mysql`. One transform and one builder make both legs,
  from the path of accounts. A guest that declares no proxy user has no
  chained leg, and the hermetic venues have none.
- The command contract asks the chained leg as it asks the proxied one.
  The login answers the last account, and is denied a file of the account
  connected as and a file of the middle account. Neither denial shows the
  middle account was passed through, so `login/path` reads the accounts
  on the session's own process ancestry, on both legs, and a walk that
  does not reach the connection is a fault, not an answer.
- The transfer contract asks the chained leg's login naming no user. Over
  `scp` and `sftp` it runs as the account connected as, as on the proxied
  leg (#2275); over `nc` it holds. A get of a file both accounts may read
  is asked on each leg and belongs to no expected failure, so a get that
  does not work at all cannot pass as that defect.
- On the proxied leg a user with a credential of their own is that user.
  A user reached by a declared chain, and root, are owed the same and are
  refused today: with `StagingRefusedError` where the leg's login may
  elevate, since the carrier signs in as another account than the one the
  commands run as, and with `UnsupportedOnUserlandError` where it may
  not (#1823). Only that refusal, by class and sentence, counts toward the
  expected failure; any other failure of those parts fails the item.
- Over `scp` and `sftp` the leg's own-credential user is carried by a
  connection signed in as them, so only the `nc` cells tell a named user
  from an ignored `user=` there.
- The setup road proves its own login before it places a file, in one
  place for every contract.
- Checked on no device: a user named on the chained leg in the transfer
  contract; a named user who is two hops away from a direct login
  (measured once by hand: commands and transfers reach them); `~/` on
  either leg, which waits on the path contract taking legs; `login` on
  the chained leg.

**As built, part 5: a transfer with a credential of its own
(2026-12-21).** No new surface. Only `ftp` can be given a credential of
its own: a credential's scope names a protocol that signs in for itself,
and `scp`, `sftp`, `nc` and the `shell` transfer ride the terminal's.
So this part is the `ftp` cells, which the transfer contract left out
until now.

- On a base `ftp` cell the login naming no user is judged as on any
  carrier and holds, since `ftp` signs in as the login there. Every named
  user is owed the same parts and is refused before anything moves, with
  `NotImplementedError` (#2284). Only that refusal, by class and by the
  sentence of the verb asked, counts toward the expected failure, and
  only when the place on the host and the local directory are unchanged.
- A third leg, `own-credential`: the same lab entry with the second
  user's credential scoped to the transfer and placed first, so the
  transfer signs in as that account and the terminal login is unchanged.
  It exists where the cell's transfer signs in for itself, which the
  product's registry answers. The leg proves its terminal login before it
  is asked. Naming no user, the file is owed to the terminal login and is
  the transfer account's today: five parts, one strict expected failure
  (#2283). Its named users are refused as on the base cell.
- On the proxied and the chained leg `ftp` signs in as the direct end of
  the credential chain, so the login's five parts fail there as they do
  over `scp` and `sftp` (#2275, now worded for every carrier that opens a
  connection of its own).
- A part of a wrong-account login counts toward its expected failure only
  in the known shape: a refused transfer is the carrier's permission
  denial and left nothing, and a transfer that should have been denied
  succeeded.
- Where no named user answers a denial over the carrier's own route, the
  login is also asked a closed directory and a withheld file, and the
  positive control shows those judges fail, so the `ftp` denial shapes
  are read by parts that pass.
- The suite reads a lab entry's credentials for itself, with one rule for
  whether a credential applies to a protocol, and a unit test holds that
  reading equal to the product's over every bed entry and leg.
- Checked on no device: commands and `login` on the own-credential leg
  (measured once by hand: the terminal is the login); `~/` and relative
  paths on it (measured once: the transfer account's home), which wait on
  the path contract taking legs; the chrooted `ftp` server with a
  credential of its own.
- The module takes about 420 s on its own at three workers, against
  about 300 s before. The lane's ceiling went from 3,150 s to 3,450 s by
  the Makefile's step, from the last measured lane (2,935 s) plus the
  module's growth.

**As built, part 6: what a put leaves onto an existing file
(2026-12-21).** One surface, `put-placement`, one module, on the bed
only. It asserts what `put` does today, from one table of measured
results keyed by who is asked for and the transfer; a transfer the table
does not hold fails as itself. Nothing here is a ruling: the page shows
the result so that it can be ruled on.

- Each put goes onto a file that already exists, and five parts read
  what is there afterwards: the login's own file, its second name (a hard
  link), a symbolic link to it (what was placed, and what the put
  reported), and the file of a program that is running.
- "The same file" is proved by a second name the put cannot reach, in a
  directory of root's: the inode is held, so a new file cannot be handed
  its number. A replaced symbolic link is proved by what it became, a
  regular file of root's, since nothing holds a link's own number.
- Measured: a user's put over `scp`, `sftp`, `ftp` and `nc` is written in
  place (same inode, owner and mode; the second name and the link's
  target hold the new bytes). Root reached by elevation replaces the file
  with a new one of root's, mode 644, so the second name keeps the old
  bytes and a symbolic link becomes a regular file. Where root is the
  login (the BusyBox guests) the `shell` transfer replaces and `nc`
  writes in place.
- The page shows four arms, each cell's own, through the observable the
  `transfer-mode` surface already uses: a user's put in place with root
  by elevation replacing; a user's put in place with root not asked
  (`ftp` takes no `user=`); root's put replacing; root's put in place.
- A running program's file: the transfers that write in place refuse,
  each with its own measured message (`scp`'s "Text file busy", `sftp`'s
  "Failure", `ftp`'s `553`, `nc`'s listener exit), and leave the file
  untouched; the same put, repeated once the program is stopped, must
  then succeed in place. Root's `shell` put on the BusyBox guests
  replaces the file while the program runs on from the old one; root by
  elevation is not asked this part. The program is known by its
  executable's inode, not by its name, at launch, after the put and when
  it is stopped.
- One strict expected failure, on the 14 `nc` cells: a put onto a
  symbolic link writes the target correctly and then reports a size
  mismatch, having measured the link (#2290).
- Checked on no device: a put that is interrupted (what is left depends
  on when the cancel lands, measured by hand and recorded on #1069; a
  cancelled or broken-off `ftp` transfer gives up its connection, and
  the next one logs in on a new one, #2291);
  named users other than root; the proxied, chained and own-credential
  legs; a sticky directory; a dangling link.
- The module takes about 200 s at three workers. The lane's ceiling went
  from 3,450 s to 3,750 s: the estimate, 3,185 s, left 265 s under the
  old ceiling, less than the 295 s this lane's runs have differed by.

**As built, part 7: a relative path with a user named (2026-12-22).**
One surface, `transfer-path-relative-user`, one module, on the bed only:
a hermetic cell's users are stand-ins with no home of their own.

- One item on each unix cell of the path domain that has a user to name:
  14 cells. For each user a put by `Path()` and a get by a bare name are
  judged: the put leaves one file, in that user's home, theirs, byte for
  byte; the get brings back the file in that user's home though a file of
  the same name with other bytes is in the login's.
- "Nowhere else" is searched, as root, by the file's own name: the home
  of every account the cell declares, the scratch directory, `/`, and any
  depth below `/tmp`, where an elevated transfer stages. After a get, the
  files the item placed must be there unchanged and nothing else.
- Measured: with `user=` a second user's and root's put and get use that
  user's home over `scp`, `sftp` and `nc`. Inside `as_user()` they use the
  login's home, as the login, over `scp`, `sftp` and `ftp`; over `nc`
  they use the block's user's. That is one strict expected failure on the
  12 cells of those three transfers (#2306), absorbed only as a success
  whose file is in the login's home alone, the login's, byte for byte, or
  whose get brought the login's bytes.
- A user whose home does not exist (the lab's `mysql`, reached through a
  proxy; its home is `/nonexistent`): with `user=` the put and the get
  each fail with a message naming the home, and leave nothing. This is
  asserted as it is today and is not a ruling; the page says so.
- Checked on no device: `user=` over `ftp` (refused for every user,
  #2284, which the transfer contract counts); `as_user()` for the proxy
  user (each transfer does something else) and for root (it cannot be
  entered without root's password); `~/` paths with a user named, which
  repeat #1722 on every transfer; the proxied, chained and own-credential
  legs.
- An item removes only names it armed just before the call that could
  create them, and it starts only where none of its names is there.
- The module adds 28 items. Run with the transfer and placement modules
  it did not lengthen their run (662 s for the three, 666 s for the two
  before).

**As built, part 8: a relative path on the legs (2026-12-23).** No new
surface and no new item: the part 7 item also asks each leg of its cell,
naming no user, and the surface is retitled for both.

- On the proxied, the chained and the own-credential leg a put to
  `Path()` and a get by a bare name are owed the home of the leg's
  terminal login, judged by the part 7 judges with the same search,
  arming and sweep.
- Measured: over `nc` the proxied and the chained leg use the terminal
  login's home. Over `scp`, `sftp` and `ftp` they use the home of the
  account connected as, as that account (#2275). On the own-credential
  leg `ftp` uses the transfer account's home (#2283). No new defect:
  both are the filed ones, seen through a relative path. Each is a
  strict expected failure absorbed only in its measured form: the file
  in the other account's home alone, that account's, byte for byte, or
  a get that brought that account's bytes and changed nothing.
- The leg helpers of the transfer contract moved to one shared place,
  and both contracts call them. Every leg's terminal is proved to answer
  as the leg's login before anything is transferred, so a leg whose
  proxy was skipped cannot pass as the known wrong result.
- Checked on no device: `~/` on a leg, which repeats #1722 as on the
  base cell (measured once by hand on `test2`); a user named on a leg
  with a relative path.
- The module with the transfer contract took 457 s on its own at three
  workers.

**As built, part 9: a login from Python (2026-12-23).** One surface,
`identity-login-library`, with one item and one control, in a module of
its own. The command line cannot name a leg, which is in no lab file,
and has no form of `as_user()`, so each login is `host.login()` awaited
in a child on a pseudo-terminal, on the host the suite opens for every
other contract.

- On the proxied and the chained leg, naming no user: the who-am-I
  command typed at the prompt answers the leg's login, the accounts on
  the session's own process ancestry are the leg's path, and the login
  ends when it is left with `exit`.
- Inside `as_user()` on the cell's own login, for one user a cell: the
  login is owed the block's user. A second user would buy a second login
  and no second answer, since `login` reads the block or does not.
- Measured: both legs land as their login through the right accounts.
  Left with `exit`, each drops to the shell the last switch was typed
  from, the login still open (#1995): the account connected as on the
  proxied leg, the middle account on the chained one. Inside `as_user()`
  the login opens as the host's login and no switch is made (#2320,
  found by this part). Each is a strict expected failure absorbed only
  in its measured form.
- The record of a login and its judges moved to one shared place, and
  the command line's contract and this one call them; so did the judge
  of a session's path, which the command contract shares. The child's
  container form and its new form run one sequence.
- Not asked on a console that serves one client: the block's own
  session and the login would share its one line. Read from the code
  and measured on no device: the login would find a shell on the line
  and be refused before its banner, which is not #2320's shape.
- Checked on no device: a block on a leg (measured once by hand on
  `test2`: the login answers the leg's login); how a login inside
  `as_user()` is left; a second user's block; `as_user(user="root")`
  (measured once by hand on `test2`: the block is refused at entry
  where no password is declared for root, so no login is made).
- The module took 45 s on its own at three workers.

**As built, part 10: several files in one call inside `as_user()`
(2026-12-23).** No new surface and no new item: the transfer contract's
item also asks each base cell, for every user with a login of their own,
one `put` and one `get` of four files inside that user's block, naming no
user. The users are the ones the relative path contract asks inside
`as_user()`, selected in one place for both and for the login from
Python.

- The put goes into a directory only that user may write and the get
  takes files only that user may read. A part passes only when every file
  is right: each one there, the block's user's, byte for byte, each with
  a success of its own, and nothing beside them.
- On a console that serves one client, a transfer inside `as_user()` is
  refused as one naming the user is: for a user with a login of their own,
  each call owes `ConsoleError`, with nothing placed and nothing fetched.
  The relative path contract owes the same there, in place of the user's
  home, and both read the one rule and the one judge.
- Measured on `test1` to `test4` over `ssh` and `telnet`, and on `test2`'s
  console. By hand on `test2` over `ssh`, `concurrent=True` and
  `concurrent=False` gave the same answers. That files overlapped in time
  was not shown, and `ftp` moves one file at a time whatever is asked:

  | Transfer | Put of four | Get of four |
  |---|---|---|
  | `nc` (over `ssh` and `telnet`) | all four the user's | all four fetched |
  | `scp`, `sftp` | an error, each file `Permission denied`, nothing placed | the same, nothing fetched |
  | `ftp` | an error, each file the server's `553`, nothing placed | each file the server's `550`, nothing fetched |

  Over `scp`, `sftp` and `ftp` every file is moved as the login (#2306).
  No call moved some files as the user and some as the login. On the
  console those three answer the same, where a refusal is owed; one file
  by a relative path is moved to and from the login's home there, and the
  call answers success.
- One strict expected failure for those three transfers, absorbed only in
  that shape: the call answered an error, each file's own entry is the
  carrier's permission denial of that very file, and nothing was placed,
  fetched or changed on the host. A mixed result fails under another
  name, outside every expected failure.
- The control offers one file of the four left the login's, one with
  other bytes and one missing. It makes its files with the login's own
  calls, so it stands whether or not the block is broken, and it proves
  the bound on the carrier's own refusals of the login. On a console it
  offers the login's calls, which moved every file, as the owed refusal.
- Not looked for: a copy left anywhere but the directory asked.
- Checked on no device: a block on a leg; a block for a user reached
  through a proxy, or for root; more files than one call has in flight,
  over the transfers that move several at once (`nc`, `scp`, `sftp`); the
  `shell` transfer, which only BusyBox guests carry.

**As built, part 11: a login the server refuses, `~/` on the legs, and a
login with no user (2026-12-24).** No new surface. Three checks the earlier
parts owed.

- **What a bare login name means (ruled 2026-12-24).** A lab credential
  holding only a login name is a login by ssh key or agent: otto dials the
  host as that user. It is not "a user with no credential, reached through
  root". The lab format has no spelling for that user yet (#2343), so the
  2026-12-09 ruling, that a declared user needs no credential where the
  login can reach it by `sudo`, is checked on no device.
- **The witness.** `nocred` has a shell and a home, no password, no key and
  no sudo rule, on `test1` to `test4`. Its lab entry is a bare login name,
  so it is a login the server refuses. A host without the account fails
  the item, naming the provisioning command.
- **What every verb owes for it.** One outcome on every cell and leg,
  whatever the login may `sudo`: the call is denied, the error names the
  user, and there is no sign of `su` or `sudo`. After a command, and after
  each transfer verb, the next call still answers as the login. A put
  leaves the host as it was; a get brings nothing to the local side.
  `otto login --user` and the login from Python owe the same: otto dials
  as the user and the server's own denial is shown, with no `su` started.
- **Measured.**

  | Call | Answer for `nocred` |
  |---|---|
  | `otto login --user`, the login from Python | refused by otto before it dials, as a direct login it cannot start; the server is not asked (#1823) |
  | `exec(user=)` over `ssh`; `scp`, `sftp`; `nc` on an `ssh` login | denied, naming the user, as owed |
  | `run(user=)`; `as_user()` with `run` and `exec`; `exec(user=)` over `telnet` and the console; `nc` on a `telnet` login | `su - nocred` is typed and the call fails on its password prompt (#1823) |
  | after `run`, and after `exec` on the console | the session is left at `su`'s prompt and the next call times out, or is reported as never run (#2211) |
  | `ftp` | refused before dialling, with an error that does not name the user (#2284) |

  Each transfer and verb owes one form of the denial, set by where the
  product dials, and the other form fails: `nc`'s put answers it in the
  file's own entry of a failed result; `nc`'s get, `scp`, `sftp` and `ftp`
  raise it. Over `ssh` the denial is the ssh library's own sentence naming
  the user, whole. On a console that serves one client, `scp` and `sftp`
  owe otto's refusal of a second login there, not the server's denial.
- **`~/` on the legs.** The relative path contract also asks each proxied,
  chained and own-credential leg one put and one get under `~/`. A part
  passes when the file is in the leg's own login's home, theirs, byte for
  byte, and in neither the access account's home nor a directory named
  `~`. Measured: `sftp` and `nc` fail both, and `scp` fails the put, with
  `~` taken literally (#1722); `scp`'s get expands `~` in the connecting
  account's home (#2275); `ftp` uses the other account's home (#2275, and
  #2283 on the own-credential leg). No transfer passes on a leg today.
- **A login with no user on a host without accounts (ruled 2026-12-23:
  naming no user is valid there).** The login from Python is asked on each
  of the seven Zephyr boards with no user named. It is not built for an
  embedded host (#1836): a strict expected failure, absorbed only as
  otto's own "not implemented" answer with no banner read.
- Checked on no device: a declared user with no credential reached through
  root (#2343); `nocred` on a BusyBox guest or in a container. By a later
  ruling the test VMs take no further accounts, and these checks move to a
  QEMU guest (#2344).

## Landing 3 — sessions and terminal mode: the record and the page

The same harness, with no product code. It is decided here because landing 4
needs it.

- **Scenarios added:** unix over telnet with `single_client_console`;
  embedded over a console; a container on a unix telnet and a unix console
  parent; a term registered under a new name (one row: it opens no session
  today).
- **Calls added:** `terminal`: unset, true, false, on `run`, `exec`,
  `open_session` and a handle opened in each mode; `expects`: none, on the
  call, on a `ShellCommand`; otto's own commands, `run_own` (which takes
  `terminal`) and `exec_own` (which does not), called as the code calls
  them.
- **The page:** one table per verb, rows a scenario and a terminal mode,
  columns the options varied alone, and a short table of the named
  combinations. The calls a dry run should refuse and does not. What the
  page leaves out, and the release it speaks for. A call that opens a second
  connection on a line declared single-client is marked against #1802, not
  shown as accepted.
- **`EXEC_SESSION_CASES`** (`scripts/render_support_matrix.py`) has three
  readers: the `exec` page, the "which session" bullets on the
  command-contracts overview, and
  `tests/unit/host/test_exec_session_choice.py`. Its prose stays written by
  hand. The record generates which scenario and call falls under each case,
  and replaces that test's table of hosts. The test's own assertions, and
  its transfer-budget and own-command witnesses, stay.

Landing 3 adds the scenarios, the calls and the tables. It deletes the table
of hosts in that test.

## Before landing 4 — the seams

No product code. An addition to this design, reviewed and approved, that
writes out what landing 4 builds against:

- the four layers' boundaries, and which way each may call;
- the planner's answer: the user and where that came from; the access
  account; the transition; what the transition needs of a session (a
  terminal, a prompt answered, state kept, a second channel); and the
  session asked for. It is one answer with parts. The session work of
  landing 6 fills its parts and never asks the identity side again. Needs
  are stated as needs, not as the names of verbs;
- the placement contract of part 4, with the stage and its path mapping.
  For a transfer the planner's answer has three more parts: whether carriage
  may write the destination itself; where the stage is, and which account
  makes it, hands it across and removes it; and the stage's path in each
  namespace it is used from. The addition also says who measures what a
  stage needs: the user's uid, gid and home, the carrying account's uid, and
  whether the staging directory can be trusted;
- who owns a route's bytes, a session's line and a stop's outcome (the
  session recovered, the session unusable, the remote end unknown), and how
  long a hold on a one-line host lasts for an application, a `login`, a
  switch, a placement and a transfer's listener; and whether a named session
  there is a nested shell under such a hold or shares `run`'s state;
- who measures what only the host can tell, how widely each answer is
  remembered, and what drops it (a connection or a configuration replaced).
  Where the planner lacks a fact it says which; its owner measures that one
  fact, once, and asks again, and the addition bounds the rounds. No fact is
  measured for a call that does not need it;
- the order of part 2 as one table over the kinds of user, the protocols and
  what the call needs, read against the record;
- what a cancelled hold leaves behind and who cleans it up; who gets the
  bytes left unread when a session is handed over; the order of setup
  (login, chain, a session setup hook);
- whether `as_user()` belongs to the host or to the task that entered it;
  when a block for a user reached by a transition switches the kept session
  (at entry, as today, or when a `run` first needs it); and what a block
  keeps between its calls. Today it is the host's session that is switched,
  at entry (`privilege.py:271-282`, `824-831`);
- admission: what is established and checked before a transfer's payload is
  carried (each account the plan names, the stage, its paths in each
  namespace), so that an unsupported combination is refused first and what
  fails afterwards is a failure of the run;
- what a project registers and what it gets, under "A project's own
  classes".

It decides who owns each of these. Measuring an implementation stays with
the landing that builds it.

## Landing 4 — identity: one planner and one executor, no outcome changed

- **Aim.** Every operation gets "a session that is U" and "this command as
  U" from layer 3: one planner, a synchronous function with no I/O, and one
  executor for the transition, its credentials, its proof and its undo.
  `run`, `exec`, a handle's switch, `AppShell`, `login`'s bridge and a
  transfer's commands move behind that seam. Today's session and connection
  objects stay underneath it.
- **No outcome changes.** Who the work was done as, who owns a file, what
  was denied and what was refused are the same before and after, on every
  row of the record. What otto types to get there may change where one
  executor replaces several; each such change is a reviewed difference in
  the record's "outside" part, listed in the addition. Where today's verbs
  reach different outcomes, the difference lives in one adapter, marked
  temporary, which landings 5 and 6 empty and landing 8 deletes. An outcome
  that only a copy produces (the bridge's credential with no password, #736)
  is kept in the adapter and changed in landing 5. The verb is an input to
  that adapter and to nothing else.
- **What the planner is given.** A snapshot of facts otto already holds in
  memory, world facts included. It does not measure, and it reads nothing
  from disk. Measured today: whether root's login works (no longer asked
  once root has no fallback), which of `sudo` and `su` reaches root, the `sudo` form and the userland's elevation; and for a
  transfer, where the user's home is and whether `/tmp` can be trusted
  (`elevated_transfer.py:58-80`). Where the planner lacks a fact it says
  which. The executor's owner measures that one fact, once, and asks again.
  No fact is measured for a call that does not need it.
- **Protocol stays a parameter.** "Is this credential a login" is asked for
  a protocol: ssh for a connection as another user and for scp and sftp, the
  term for a session's own login (`connections.py:841`, `867`,
  `1101-1115`). The planner keeps that argument and does not replace it with
  the host's term.
- **Test.** The record regenerates, the session rows of landing 3 included.
  Where one executor replaces several, the lines otto types may change, as
  a reviewed difference in the record. What a caller can observe (the
  result, who ran it, what was refused or failed) does not change in this
  landing: a difference of that kind stays in the adapter until its pull
  request in landing 5. Assertions about the outcome (who ran it, who owns
  it, what was denied) are kept apart from the text otto typed, so that a
  simpler sequence does not have to imitate the old one. Controls that make
  the planner choose the wrong means, the wrong credential and a wrong
  refusal must each turn a test red. The tests that exist stay, except
  those that call a copy this landing deletes. Those move to the seam first,
  in a pull request with no product change.
- **Left alone.** Error types and messages; what a dry run does;
  `register_login_proxy` and the narrow context a proxy is given, which must
  not re-enter the host while its session is being established
  (`login_proxy.py:53-128`); the taught override seams (`_run_exec`,
  `_exec_on_manager`, and a class's public `run`, `exec` and `open_session`).

Landing 4 adds the planner, the executor and the adapter, with their tests.
It deletes the copies they replace; the addition lists them.

## Landing 5 — identity: the guarantee holds on unix hosts

One mechanism per pull request, not one row. Each pull request fixes one
shared piece (the transition for a user with no credential; `login`'s way
in; getting in as the user first; placement on every backend; the default
user; the end of root's fallback), moves
every caller of that piece, and lists the rows of the table it changes, the
issues it closes and the expected failures of landing 2 it removes. It takes
in the 26 open identity issues.

Its addition answers, from the record and from landing 2's measurements:
what `run` keeps of a session opened as another user, and which session the
host's `send` and `expect` then write to; how a connection
opened as another user is handed to `login`'s bridge, and which prompts go
to the person at the terminal; the stage a carrier with accounts of its own
(ftp) writes to, and the field by which a host's entry maps an ftp server's
paths; the one result of a put onto a file that exists (part 4); whether a
file can cross between two accounts without root; the local host.

It is done when no row of part 6's table for `run`, `exec`, `put`, `get` and
`login` on a unix host is marked "Change" or "Open", and no expected failure
of landing 2 is left. A named session's and an `AppShell`'s rows complete
against landing 6's contracts, through the same layer 3 seam. A
container's rows are fixed in landing 8, against container cells, and
landing 8 does not move a container's code until its identity and stopping
contracts pass: the behaviour is corrected first and the code is moved
after. Until then the page names each as open.

Each pull request says what it adds and deletes. The declarations on the
families page are corrected here.

## Landing 6 — sessions and terminal mode: the bed, the session half of the plan, one refusal

Opens with its own addition. What this document fixes:

- **On the bed:** a second terminal leg on the command contracts, on cells
  whose facts say the surface has a second mode; the options contract's arms
  without a terminal; a named-session contract (state is kept within a
  session; on a host with independent sessions it is not shared with `run`;
  on a console the refusal is asserted; its user is the one that applied
  where it was opened, checked inside an `as_user()` block and after it);
  the application-shell contract of "Two contracts on every session", on
  every cell. On a container cell it is the other contributor's work, held
  to the same contract ("An application shell in a container").
- **The session half of the plan.** Taking a session moves behind the seam
  landing 4 put in: the terminal mode, which session, the pool, and who
  holds a one-line host. It fills the session parts of the planner's answer,
  with the same test as landing 4. Whether a line serves one client becomes
  a fact layer 1 states, not a test of the term's name (#1802). What happens
  to the private hooks named in the docs (`_shares_one_line` and
  `_idle_exec_sessions_kept` on the hosts architecture page,
  `_plans_plain_exec` in the 0.21.0 notes) when a project overrides one is
  for that addition.
- **One refusal:** every refusal carries a stable reason code and the facts
  of the call. One reason covers many rows of the page, and a project's own
  scenario has no stock row, so a row links to its reason and not the
  reverse. A refusal that needs no device fires under a dry run too. A
  refused option and a refused verb are two errors under one base, each also
  the type callers may be catching today. No refusal is left unclassified.
  The page's data stays off the product's import path.

## Landing 7 — the terminal gaps and `mkdir`

In an order Chris sets from the page: #1802; `terminal=True` on local `run`
and `exec`; a `terminal` option on `AppShell`; no-terminal mode on a hooked
or proxied host; `mkdir` on transfers (#1805), as part of the placement
contract. Each gap is filled as a fact layer 1 states or as part of that
contract. No landing adds a test of a term's name.

## Landing 8 — the restructure: finish under the seams

By now what the operations and layer 3 offer does not change. This landing
moves what sits under them and deletes the adapters. It decides no boundary:
the seams were decided before landing 4. Each row of its table still has a
choice that waits on its measurement. A container's identity rows are fixed
here, after the container cells give them a contract seen red. The container
cells are published when this landing ends, with an application shell on
each parent the suite has.

`~` in a transfer is checked here for the hosts landing 2 leaves out
(part 4, "`~` is a home"): on a container cell, a `put` and a `get` by a
`~/` path land in the home of the user named on the call, of the
`as_user()` block's user, of the declared service user, and of the
image's own user when none is declared, each placed as that user, not by
`docker cp`'s write; a container user given as a number with no account
entry refuses `~` before any byte moves. On an embedded or one-line host
with no account database, `~` is refused before any byte moves.

| Part | Direction | Must be measured first |
|---|---|---|
| One session core over routes | The core takes a route; ssh, local, telnet, console, the dry-run twin and the login bridge each supply one. The bytes and the closing of a route are layer 1's; framing and recovery are layer 2's. Today's `ShellSession` hooks are not copied across one for one | Reads and unread bytes; what a stop reports; close against abandon; the hand-back of a line that outlives its session. The tests bound to the transport halves of `ShellSession` (by a reviewer's count 16 test subclasses in 13 files and 54 private reads in 14 files) move to a supported seam first, in a landing with no product change |
| Layer 1 hands out routes and file clients | The switch on the term's name goes; a registered term gets sessions; the local machine and a container become layer 1 providers | What a backend registered under a shipped name inherits (`connections.py:677-706` opens sessions today) |
| Stopping and exact output once | The in-container stop of the paused container-cells design; #1200 | On both terminal modes: timeout, cancel during open, close, rebuild, loss of the parent, a dropped `docker exec -it` client |
| Containers on any parent; one-line hosts | A container session on a parent that is not ssh; application shells and named sessions on a console or embedded host | How a container session is entered and acknowledged; where the entering command is interpreted under a hook or a proxied login; who holds the parent's line and channels |

## Landing 9 — the other host verbs

A later wave of 0.23 (Chris, 2026-12-08). It needs the seam of landing 4 and
the fixes of landing 5, and holds up nothing. It opens with its own
addition. What this document fixes is part 7 of the guarantee:

- the ruling on root work inside a block, and the list of verbs that
  elevate by their nature;
- the inventory of every exposed verb and public method, by group, on every
  host class, kept by a test;
- one pull request per helper that decides identity or elevation for itself,
  moving it and its callers to ask layer 3;
- the rule over names, and the import boundary once the higher verbs have
  moved out of the modules that hold the lower layers;
- the bed check per group, written first and seen red where a verb
  diverges;
- `--user` on the verbs built from the operations, if Chris accepts ruling
  7.

Recording these verbs enlarges the shell model of landing 1 by the scripts
they type, and landing 9's plan estimates that.

It is done when the inventory lists no verb of the first three groups that
reaches a unix host around the operations. A container's verbs follow
landing 8.

## A project's own classes

What a project registers, and what the layers then give it. The addition
before landing 4 writes these out as contracts.

| A project adds | It supplies | It is to get |
|---|---|---|
| A term | A layer 1 provider: how to reach the endpoint and as which realm's accounts; the terminal modes, clients and channels it has; a route's lifetime and what a stop does | Sessions, commands, named sessions, application shells and `login` where those facts allow; every transition; the command carriers (nc, the shell backend); the standard refusals |
| A transfer backend | Carriage: a file client, or a need for the command runner; what it needs at once on the host; whether its direct write matches the placement contract; its stage and path mapping | The user, placement, permission checks, cleanup and the common outcomes |
| A login proxy | What it does today: the lines to type, the prompts and the undo (`register_login_proxy`) | The full credential at every entry, the proof of identity, the bounded wait, the undo, and use by commands and `login`; by placement too where the proxy leaves the file system's view as it was, or says how a stage is seen from inside it |
| A host class | How it is built, which providers it has, its dialect and its declared limits. A class that overrides `exec` answers for the user its override is handed | Every operation, the identity and session rules, conformance, and its commands on the CLI |

What a project gets depends on its facts: a device with no login gets no
users, and a line that serves one client gets no second session.

Today a registered term gets connections and no session
(`session.py:8086`), and a transfer backend's protocol is a separate table
of names (`transfer/registry.py:273`). Adding a term or a backend must not
need an edit to a central switch, and a new kind of user must not need a
row per verb.

The harness of landing 1 needs a built host, its world facts, a way to build
it again fresh, and a shell model that knows any script the project's own
proxy or application types. In the first landings it is not shipped, and the
page covers the stock families. A project does not have to adopt that
harness to be certified: the extension tests are small contract fixtures,
one for a provider, one for a transition and one for a carrier. Shipping
them is a public interface and gets an issue and a design of its own. Until
then goal 7 is not met.

## Breaking changes

Landings 1 to 4 have none.

Landing 5 changes behaviour on purpose. Each row marked "Change" changes
what a call does for a setup that relied on today's answer, and each is
listed in its pull request and judged against 0.22.0. By the test under
"Constraints" (a user's setup, inputs or parsed output stops working):

| Change | Judged |
|---|---|
| Otto gets in as the user themselves first (ruled), and a user whose own login the server refuses is not then reached by a switch (ruled) | Breaking where a server refuses a user's own login and `su` to them works: `run(user=U)` works there today, and then needs U's credential given a chain through the login |
| `as_user()` binds the user, and work for a user otto can get in as does not take the login's session because it is inside a block (follows from the row above) | Breaking for a block that relied on that work sharing the switched session's state between its calls (a `cd`, a variable). When a block for a user reached by a transition switches, and what a block keeps, are decided in the seams addition |
| `login` inside `as_user()` is the block's user (follows from parts 1 and 3) | Breaking for code that opened a `login` inside a block and relied on the host's login |
| The host's login is the default user on every verb (ruled) | Breaking where a transfer's protocol has an account of its own: the file's owner changes, a relative path moves to the login's home, and where no account can hand the file across the `put` is refused |
| A named session takes the user where it is opened (ruled) | Breaking for a caller that relied on a session opened inside `as_user()` being the login's, and for `open_session(terminal=False)` on ssh inside a block whose user is reached by a switch |
| A declared chain is the way for a transfer too (ruled) | Breaking where the chain no longer works and the transfer went through root. Not otherwise |
| Root's refused login no longer moves on to elevation (ruled) | Breaking for a transfer as root on a host whose entry gives root a direct credential the server refuses: it works today by the fallback, and then needs root declared as reached through the login |
| A put over ftp always passes through a stage and is placed by the term's session (ruled: ftp's job ends at carriage; that it is always a stage is under "Calls I made") | Breaking where the term's session cannot find or take what ftp carried: a server with paths of its own needs them mapped in the entry, and a file ftp wrote as another account needs one that can hand it across. And a destination that named a path in ftp's own tree then names the shell's |
| One result for a put onto a file that exists | Breaking for whichever path changes. Judged in landing 5, when Chris rules on it |
| A container's `put` and `get` with `user=` act with the user's permissions | Breaking where a setup relied on the daemon's: a file the user may not read or write is then denied |
| A refused user that then works (`login --user`, ftp, the local host, a console transfer) | Not breaking |
| `--user` on the host verbs built from the operations (proposal, landing 9) | Not breaking, where the dispatcher leaves alone a verb that has a `user` parameter of its own. The help and completion surfaces are reported before it lands |
| A higher verb's root work is done by the user that applies elevating (proposal, landing 9) | Breaking for a verb with root work run inside a block whose user may not elevate. Judged in landing 9 |

Every later landing lists its own, each a difference in the record.

## What this costs

- **The three contracts of revision 18** are costed where they are
  written, under "Where they land".
- **Landing 1** was estimated at three to four thousand lines beside the
  tests and measured at about twenty-four thousand (some fifteen thousand
  of harness and nine thousand of its own tests), with a committed record of
  about 2.7 megabytes, and a model that must change whenever a
  script otto types changes.
- **Ruling 2** costs the rows marked "Change": twenty-seven in part 6,
  one of them only after Chris has seen landing 2's measurements, and
  three of them published on the families page; and four more in
  part 7, which are landing 9's. Two rows are marked "Open": root's
  result for a put onto a file that exists, which Chris rules on in landing
  5. It ends the one exception to the refused-credential rule, root's on a
  transfer.
- **Ruling 5** costs one more reviewed addition before landing 4, and a
  larger landing 4: it moves the executor as well as the decision. In return
  landing 5 changes shared pieces and not each caller, and landing 8
  decides no boundary.
- **Ruling 1** puts application shells on a console in the last landing, and
  leaves an `AppShell`'s and a container's identity breaks open longer than
  a unix host's.
- **Landing 2** needs bed time for its measurements and may raise the
  conformance lane's ceiling.

## What Chris ruled

Chris approved rulings 1 to 6 on 2026-12-08. Ruling 7 is landing 9's.
Ruling 8 he made the same day, on seeing the first record.

1. **The order**, by the table under "Approaches": both records first, then
   identity through to the fix, then sessions.
2. **The guarantee.** Parts 1 to 6 under "What `user=` guarantees", and part
   7 as the scope of landing 9. Ruled on
   2026-12-08 and written in: a call is supported or refused; ftp's job ends
   when the bytes are carried, and the term's session makes the ownership
   right; otto gets in as the user themselves where a credential of theirs
   applies; the other verbs' conformance is a later wave; a declared direct
   credential the server refuses denies the call, for root as for anyone.
   Four points were
   still proposals that night, and he approved them as written: the host's login as
   the default user on every verb; a named session, and an `AppShell` that
   opens one, taking the user that applies where it is opened; a call's user
   fixed before its concurrent work starts; a declared chain as the way to
   its user for a transfer too. "Breaking changes" says what each one breaks.
3. **Two classes beside "cannot", and a mark.** "Ruled" cites where; "not
   built" needs an open issue; "accepted, against the guarantee" needs one
   too. "Cannot" stays as strict as it is.
4. **The page may land with refusals marked "unclassified".** Chris then
   rules on real rows, and the count can only fall within a landing.
5. **The layers**, under "The layers", and deciding the seams in an addition
   before landing 4.
6. **A number** for how far a host command surface's local file operations
   may rise across the whole work. Ruled 2026-12-08: up to 200, with room
   beyond it; each landing reports what it came to and Chris approves or
   denies it. "The goal right now is just interface shaping. We can focus on
   performance later." Ruled the same day: a path given to a transfer over
   ftp is the host's own file system path, as with scp, never the ftp
   server's view; and a user is refused only where the user the work is for
   cannot be reached by any means, never because that user cannot log in to
   the host themselves. And the last two of ruling 2's six proposals are
   settled: a declared direct credential that the server refuses denies the
   call, with no fallback to a switch, and root has no exception to that,
   so a transfer's fallback from root's refused login to elevation goes.
   "The underlying assumption is that you use the shortest path to a user,
   either with valid credentials or with proxying, if proxying is needed."
7. **`--user` on the host verbs that are built from the operations**,
   offered by the dispatcher and not by each verb, meaning part 1's user for
   the call, reached by part 2's order. It belongs to landing 9, the later
   wave, with the ruling on root work inside a block.
8. **Every verb exists on every kind of host.** Ruled on 2026-12-08, after
   the first record: "Login should definitely be supported on all host
   types. The same with run, exec, put, get, and AppShell. Maybe not all
   options are supported there, but the verbs should all exist, and an
   AppShell should function."

   Applied as (the author's reading, his to correct): a verb missing on a
   kind of host is a break with its own issue, classed "not built" (#1826,
   #1836, #1837). An option a kind of host does not support may be refused,
   and each such refusal still gets its class: "cannot" where the device
   makes it impossible (`run(user=)` and `sudo=` on a device with no
   accounts), and unclassified until he rules where it is not yet decided
   (`put` and `get` with `user=` on that device are among those).

9. **The first record's undecided rows, its budgets and its lanes.** Ruled
   on 2026-12-09, on landing 1's pull request. The next landing applies
   them to the reading, its pinned counts and the pages.

   - **A named user must be declared for the host.** "Setting the user
     should only be denied if the user does not exist for that board. This
     generally solves the problem for invalid users and for hosts that do
     not define any user accounts." One rule on every kind of host replaces
     the device's own refusals of `user=`. It narrows ruling 6: a user the
     lab does not declare for the host is refused even where the login
     could reach it. A declared user needs no credential where the login
     can reach it by `sudo`.
   - **A credential is valid for its protocol.** "If it's a valid user for
     the protocol that they are requesting, they get through. If they are
     not a valid user for whatever protocol they're using, they would be
     denied." The protocol is the one that carries the call: the term's
     for `login`, ssh for scp and sftp, ftp for ftp. A credential with no
     scope is valid for all of them. So `login --user` naming a user with
     no credential for the term's protocol is refused, and otto does not
     start `su` for the person to answer.
   - **An ftp transfer whose own ftp credential the host refuses** fails at
     that login, with no other route tried.
   - **File modes are a fact of the file system.** Hosts support `mode=`
     unless they say otherwise, and an embedded host says otherwise by
     default (FAT and LittleFS have no permission bits). `mode=` is refused
     before any byte moves only where the file system has none.
   - **A container's `run(terminal=False)`** is a gap to document, not one
     to close in 0.23.
   - **The record's five budgets**, approved as proposed: 2,900,000 bytes
     in all, 540,000 for the steps table, 340,000 for the largest scenario,
     5,500 rows, 2,100 simulated seconds.
   - **When the harness runs.** The unit lanes read the committed record
     and never generate one. One small lane, on one Python and without
     coverage, generates and compares when a pull request reaches
     `src/otto` or the harness; nightly and the release run it on every
     Python.

   Calls the author made on that pull request, his to overrule: the harness
   runs every wait as `asyncio.wait_for` did through Python 3.11, so one
   record holds on every Python and shows the older interleaving of
   concurrent work on 3.12 and later; and a test of the generation lane may
   take 600 seconds.

10. **The frame and application shells, 2026-12-09.** In his words: "We
   need to make sure that the command frame in every kind of session is not
   leaking. And by leaking, I mean the command start or end frame is showing
   up in regular info logs. This should be applied to all possible
   terminals and login methods, including login proxy users." And: "we need
   to make sure that app shells work in all kinds of terminal sessions and
   host types, including Docker containers." Docker "is another key aspect
   of the conformance work". Written in as goals 10 and 11 and "Two
   contracts on every session". Then: "please add to the spec when we
   are verifying proxy users that we should add a proxy user to the lab.
   For example, the MySQL app shell should probably have a MySQL user that
   mimics a common pattern seen in database administration", written in as
   "Proxy users in the lab"; and the leak is filed (#1888) and "fixed
   first before the further actions are taken for the conformance
   changes", written in under landing 2. Then: another contributor is
   working on application-shell conformance inside a container, so it is
   not part of this work, "but it will be important when they put out
   their PR with that fix to know what we were thinking ... We don't want
   to have conflicting testing standards", written in as "An application
   shell in a container: another contributor's work".

11. **`~` in a transfer's path, 2026-12-10.** In his words: "handling of
    the tilde character to mean the Remote ends home for locations on
    remote hosts and the local user's home on local hosts. This should
    apply to all file transfers FTP might be a difficult case, but
    otherwise I think all of the other file transfers should get that
    basically for free. So FTP might need some customization on top of
    that to make it conform to other protocols." Written in part 4
    ("`~` is a home") and as checks in landings 1 and 2. Then: "We would
    need to think that through to make sure that the home that is
    evaluated is of the end user after the proxy, as opposed to the
    initial access user." Written in as "Through a proxy, the home is the
    end user's", with a bed check that catches a home read from `$HOME`.
    Then: "the local home should always just be the literal user that is
    running [otto]. It should never be the run as user, basically the user
    that someone else is trying to run under for lab reservations. That's
    a separate mechanism. The tilde should always evaluate to the actual
    user's home that is running it." Written into part 4's local side.
12. **The sweep of open issues, 2026-12-12.** Chris asked that every
    command and transfer inconsistency filed in the previous weeks be
    covered by the conformance work, "both in verification and in fixes",
    then agreed to add the missing contract rows to this document, and
    asked for "a more cohesive structure for what we want to support and
    certify". Written as goals 12 to 14 and "Three more contracts, from
    the open issues". He ruled the closures: #1408, #1461, #1348, #1817,
    #1705, #1449 and #2009 closed as not planned; #1357, #1723, #1848,
    #1577 and #2010 closed as duplicates; #1214 and #1329 stay open
    ("still planned", and "you don't want a bunch of unnecessary stuff to
    be created"). And: "a container host should inherit from remote host,
    because we only want to support Docker containers on a remote host"
    (#1944). Not yet ruled: whether #1448 is planned at all, the three
    contracts themselves, and where each lands.

Coming later, with evidence: each refused row's class; the one result of a
put onto a file that exists, for root and for anyone else (part 4); the
conformance lane's new ceiling; whether a guest's provisioning changes, if the plan's
measurement finds no cell where root's login is refused or no `su` cell
whose login is not root; the order of the terminal gaps and `mkdir`.

## Calls I made, approved with the document

- A cell that breaks the guarantee today gets a strict expected failure, not
  an omitted check. This is the 2026-11-13 rule applied.
- A project's own classes do not get rows in the first landings.
- The identity record covers the scenarios, kinds of user and world facts
  listed under landing 1, and names what it leaves out.
- `AppShell` and containers are outside the first bed identity contract.
  `login` is inside it.
- On Chris's words of 2026-12-08, which named `login` and "basically all
  host accesses", these refusals of a named user moved to "Change": `login
  --user` for a user with a credential of their own or with none; `put` and
  `get` with `user=` over ftp and on the local host; a console transfer as
  another user; a chain user's transfer on a login that may not elevate; a
  container's `run` as a second user. He may move any of them back.
- At `login`, a password prompt otto has no answer for goes to the person at
  the terminal.
- The local host's missing `login` is "not built".
- "As if it was done as that user" is read to include what the user may not
  do. So a `put`'s last step and a `get`'s first run as the user, as the
  elevated transfer does today. A change of owner after root's copy would
  land a file where the user could not have written it.
- Identity is drawn as a layer above the session, because a transition is
  typed through a session's send and expect. Astra's review drew it so; mine
  had merged the two.
- Where otto got in as the user over a carrier whose accounts are the
  host's (scp, sftp), the carrier writes the destination itself and its
  write must meet the placement contract. A backend whose write does
  not is changed, not staged.
- Chris's words on ftp ("that is its job. And then the terminal protocol
  would take over") are read as: a put over ftp always ends at a stage and
  is placed by the term's session, also where ftp's account has the user's
  name; and with no user named the file is for the host's login, which is
  part 1's first point.
- The term's side makes the final write as the user. It does not let ftp
  write the destination and correct the owner afterwards, which would land
  a file where the user could not have written it.
- ftp's paths are taken to be the shell's unless the host's entry maps
  them.
- A put onto a file that exists is proposed as a write in place for a user
  who is not root, and left for a later ruling for root. Neither the shell
  backend's rename nor root's replace rule is changed before Chris has seen
  the bed's measurements.
- A user whose own login the server refuses is a refused credential, and the
  entry is where a setup says otherwise, by a chain. Otto does not fall back
  to a switch, for root either. Ruled 2026-12-08.
- Under Chris's order of means a host's `as_user()` is read as binding the
  user for the calls inside it. Work for a user otto can get in as does not
  go through the login because it is inside a block. When a block for a user
  reached by a transition switches is left to the seams addition.
- A higher verb's root work is proposed as elevation by the user that
  applies, as `sudo=True` is. Chris rules on it in landing 9.
- `login` inside `as_user()` is the block's user, by part 1's order.
- On a proxied login, elevation is by the account the chain ends at, as
  today.
- A refusal carries a reason code. A row of the page links to its reason.
- Landing 5 is named for unix hosts, since a named session's, an
  `AppShell`'s and a container's rows are fixed later.
- On a host whose one line is in use, a second login is not "possible" in
  the sense of Chris's order of means, so the way to another user there is a
  switch on the line.
- "Every host verb gets it for free" is held by three checks: an inventory
  of verbs by group, a rule over names, and a bed check per group. They are
  landing 9's.
- A tunnel and the probe work on layer 1 itself. They are named as such in
  the inventory and are not operations in the sense of the layers' table.
- The record notes which session served a call from inside otto, by an
  observer that changes nothing.
- The doubles go beneath otto's own wrappers for ssh and telnet, not at
  them. The relay program of a local terminal session and the terminal leg
  of `login` are not recorded.
- Time is virtual in a generation run, with one run on the real clock
  compared per landing (`OTTO_HOST_RECORD_REAL_TIME=1`).
- The environment a command gets as a named user is recorded, not promised.
- Otto tries another means only where the host alone can tell which works
  (which elevation, whether `su` asks). A declared credential
  the host refuses fails the call.
- The bed marks an outcome as measured, not a means.
- The families page stays as the declared summary; the new page is what the
  code does; the tested list of where they disagree comes with landing 5.
- Per-guest facts about `sudo` live in a table in the conformance suite,
  where the two constants are today, not in the lab file.

Revision 15, not yet approved:

- A DEBUG record of the session's own traffic may hold the frame. The
  contract reads INFO and above, and the command output records at every
  level. Strike this and the contract reads DEBUG too, and the session's
  traffic log must drop the frame.
- Container cells enter the suite with the frame contract, unpublished, and
  are published at the end of landing 8.
- The application an application shell drives on the bed is `sh -i` with a
  set prompt, plus `python3` on one cell.
- The eight items a container application-shell pull request is read
  against, and that the container cells have one definition whichever
  lands first.

Revision 16, not yet approved:

- `~` is resolved by otto, once, before the backend, rather than left to
  each carrier, so that ftp and nc need no case of their own. Whether the
  other carriers would "get it for free" is not assumed: the record
  measures what each does with `~` today.
- "The remote end's home" is the home of the user the transfer is for, so
  `~` follows `user=`, `as_user()` and a proxied login. It is resolved
  before `default_dest_dir`, so a `~/` destination ignores that setting.
- Only a first part that is exactly `~` is a home. A first part `~name` is
  refused until Chris rules on it; a `~` anywhere else is an ordinary
  character. A file named `~` is reached as `~/~` or by an absolute path.
- The home is measured by `account()`, extracted for every backend: the
  shell's `~name`, which reads the account database, never `$HOME` or a
  bare `~`. An empty identity proof or a missing home refuses `~`, never
  falls back to the access account.
- "The user running otto" is the process's real user id, looked up in the
  account database, not `$HOME`: under `sudo otto` that is root, and an
  exported `HOME` does not change it. This differs from the `~` in otto's
  own settings, which keeps `$HOME`. Strike this if a person's `HOME`
  should win for transfers too.
- On the local host with a user named, `~` is otto's own home while a
  relative path is that user's; I read "always" as covering this case too.
- In a container, `~` is the transfer's user's home in the container's
  own account database, in part 1's order, ending at the image's own user
  when none is declared; `docker cp` ends at a stage like any carrier
  whose write is not the user's. Checked in landing 8.

Revision 17, not yet approved:

- Two pull requests, as the revision note says. Container cells and the
  `login` terminal capture are the second.
- A leak fails the test item whatever its expected-failure mark says, and
  the sinks are also read for marker ids minted before the item.
- A control that injects a leak counts as passed when the instrument finds
  it in all three sinks; it is not reported as an expected failure, which
  the matrix collator refuses.
- The named-session contract leaves single-client consoles out of its
  domain: opening a second client on a one-line console is the condition
  that has wedged one before. The refusal is asserted once otto refuses
  before it dials (#1980).
- The output contract runs the first case of each output shape on the bed,
  not every case, to hold the lane's time.
- With `sudo=True`, the prompt line otto sets is part of the command's
  value where sudo asks a password, and `run` and `exec` differ on the
  same input in two measured ways. The identity contract asserts what the
  bed gave, cell by cell; whether the prompt line is a leak is Chris's to
  rule on (#1981).
- The lab's proxy user is the guests' existing `mysql` account, reached
  with `sudo su -s /bin/bash`, on three unix guests. Its home does not
  exist and its shell is `/bin/false`. A real home for it and a second,
  restricted account need the guests provisioned again, and wait for
  landing 2.
- The stored lab-loading record and the inventory twin were edited by hand
  for the one proxy credential; the pull request names both.
- The fix for #1984: a handshake that needed more than one probe sends one
  closing probe and reads to its answer. Where that answer does not come
  by the handshake's own deadline, the line cannot be shown clean and is
  not handed to a reader: the open fails and names the init timeout, and
  a recovery retires the session. A healthy host slow enough to answer
  its first probe late, with little of the deadline left, now fails an
  open that used to succeed. Strike this and such a session opens with
  the earlier answers possibly still on the line, or a state is built
  that makes the next reader drain first.
- A probe's write is not bounded by the deadline its read is; bounding it
  with the existing helper changed what two telnet tests pin, so it is
  filed (#2000), not done.
- Running one application inside another landed on main during this
  work and goes through no frame contract yet (#1999), which also holds
  a leak claimed by reading there and not reproduced.
- The bed lane's ceiling is raised by the Makefile's own rule from the
  measured runs, which are in the pull request.

Revision 18, not yet approved:

- Three contracts, not one: what a command returns, how a failure is
  told, and what a path means fail for different reasons and are fixed in
  different code.
- They are arms beside the output, frame, timeout, cancel and transfer
  contracts, not new suites. Each bed arm is a surface of its own with
  one control; a row that needs a double is a unit test on landing 1's
  doubles, with no cell and no matrix row.
- The path contract checks each half of a transfer alone, with a new
  file-checksum command in the suite's vocabulary.
- The order in "Where they land": the path contract with no user
  before the command contract.
- Each contract lands before its fixes and holds no fix up; the places in
  "Where they land" are mine, and the order is Chris's (ruling 1). The
  path contract's half with no user comes first, so the open transfer
  fixes do not land with no contract.
- Carries, watches, claims: only a reproduced break is a strict expected
  failure. A rare failure is asserted plainly and watched. An
  unreproduced claim is decided by the item's first run, and a green one
  is a proposal to Chris to close the issue.
- Timing-dependent stimuli run on a double in the hermetic suite, never
  on the bed.
- A follow-up call with the cell's distinct-answer command is the check
  for an answer left on the line.
- A put is read back by a command and a get's source placed by one, each
  compared by checksum, never by a second transfer.
- A lost connection is asserted on a transport double. A cut on the bed
  is a later widening, of one error, only if it touches one cell.
- Container cells are built on unix ssh parents only: the two the paused
  design measured, `alpine:3.20` on test3 and `centos:7` on test1. In the
  second frame pull request they are drawn by the frame contracts alone;
  the timeout, cancel, output, log and dry-run contracts take them in
  afterwards (#1794), and they stay out of the published matrix until
  landing 8.
- `login` runs as a child process on a pseudo-terminal, so the suite does
  not see the marker ids it mints. A test-side wrapper around the child
  records them to a file, and the frame check reads the terminal's bytes
  and the child's `session.log` with the function the other frame
  contracts use. A plain `login` mints no marker (only a proxied or a
  hooked one does), so there the check finds otto's fixed tokens only.
  Its control has the child mint one marker of its own, types it at the
  prompt, and must find that marker in both places. A `login` to a
  container is driven at `BaseHost.login`, one layer below the command
  line, because a container reaches the command line only through a
  project's compose file. No product code changes for any of it.
- #1828 is the `login` item's round trip on the container cells in the
  second frame pull request; #1995 lands with landing 2's `login`
  checks.
- What the `login` contract covers, and does not. It runs on every unix
  cell over ssh, telnet and a console, and on the two container cells.
  Its "proxied" leg is `login --user <a proxy user>` where the lab
  declares one (three unix guests, over ssh and telnet), which is a
  switch to a user reached through a proxy, not a host whose own login
  is proxied as the other frame contracts' proxied leg is. No hooked
  login is driven, though a hooked login mints. So goal 10's "every
  way of getting in" is not yet met for `login`: a host whose own
  login is proxied, and a session hook, are still to add.
- A console whose server does not parse telnet is left out of the
  `login` contract. The contract's first bed run found that a `login`
  there types stray bytes and loses the first keystroke (#2037,
  confirmed on the bed), and a failing login can leave that console
  logged in for every later lane, so the cell is excluded with the
  issue as its published reason rather than marked as an expected
  failure. It comes back with the fix.
- A `login` discards what is typed before its banner (#2038, low). The
  contract waits for the banner and the shell's prompt, as a person
  does, so it does not check that.
- Whether `session.log` is complete is not the frame contract's subject.
  Requiring the typed command's answer as a line of the log found that
  the log loses text after a private-mode escape sequence (#2046, which
  also loses text from logged command output). Carried on the `login`
  surface it would have published that surface as broken on GNU/Linux,
  which it is not, so the check is out of the frame contract. #2046 is
  fixed since: one function answers "what is an escape sequence" for
  every reader of host text, and the two unit tests that pinned the
  defect pass. The completeness check belongs to "A failure says what failed"'s neighbour, the log contract,
  when that takes in `login`.
- The item-by-item expected-failure support is built in this pull
  request, with its own tests, and nothing declares it yet. The path
  contract uses it rather than bringing it.
- When a device is measured over some routes and excluded over another,
  the stored row reads as measured (#2044). For `login` a generated
  paragraph on the command-contracts index says what is and is not
  checked.
- `login` on the local host and on an embedded host joins landing 7's
  list rather than getting a landing of its own.
- The issues listed as outside conformance stay open on their own tracks.

Revision 18 leaves these to Chris, and writes no assertion that takes a
side:

- The one shape of each of the five failure outcomes, from the measured
  table; whether `exists`, `ls` and `glob` raise; what the next call does
  after a lost connection.
- Whether trace lines a user turned on are part of a command's value.
- #1981 (sudo's prompt line), #1876 (an empty batch), #1682 (an `expects`
  pattern against otto's end record).
- Patterns in a remote path, and whether `~name` becomes a home (#1722,
  #1830); until then part 4's refusal of `~name` is what is asserted.
- A relative path on an embedded host with a mount (#1835), a missing
  directory (#1805), and what an embedded command returning -1 reads
  as (#1605).
- Whether one ssh cut on the bed joins the conformance lane or stays in
  the chaos lane.
- Two sources with one name: whether the earlier entry is refused too
  (#1670). That the later one does not succeed is asserted either way.
- What a container declared on the local host becomes.
- Whether #1448 is planned.
- The session additions' outcomes that are refusals: a reserved session
  name (#1706), and a close that undoes proxy hops (#1388).

## Left to the builder

- Module, class and file names; where the harness and the record live.
- The doubles and the shell model, from the spike.
- The names of the recorded steps and the symbols for random names.
- Whether a proxied-login leg and a terminal leg are cell fields or legs
  like the hooked leg, and how verb and kind of user become axes of an item.
- Which CI-only lanes a new module trips.
