# Host parts and conformance accounting: design

**Status:** APPROVED by the maintainer on 2026-12-31 ("if nothing major has changed, then I approve it"), as draft 8. The two reviewers (Fable and Astra) converged after seven rounds, and a fresh reader's nine planning questions are answered in the text (section 14). The log of every point is `2026-12-31-host-parts-conformance-design-review-log.md`. Changed since the draft he read, none of it a change of design: the numbers of section 1 and the wording of section 6 (the #2482 check became a Python check), the issues of step 9s, and the decisions recorded under section 12.

**Relation to the December design** (`docs/superpowers/specs/2026-12-08-host-access-layers-design.md`, #1800): this document replaces its ORDER of work and adds the axis it lacks (what kind of device a host is). It keeps its four layers (access gives bytes, the session core runs commands, identity, operation), its identity design (#1822, #1823, #1827), its session record and contracts (#1820, #1824), its seam addition (#1821) and its rule that each decision is made once.

**Evidence it rests on** (planning notes, not committed): `2026-12-31-stocktaking-breakage.md`, `-product-structure.md`, `-conformance-tests.md`, `-assessment-astra.md`, `-assessment-fable.md`. Numbers below are from those files unless marked "measured 12-31".

## 1. Why

The maintainer's words: fixes are made "very, very surgically, as opposed to thinking about a more general approach that benefits all hosts", Zephyr "seems to completely or partially be forgotten at times", and "the ability to handle all kinds of hosts that are not currently just in this test bed and be flexible enough to be open-ended is the larger goal".

What the evidence shows:

- 236 real faults since 1 November. 46 % were in behaviour that was already right for another kind of host or connection.
- The product decides by asking for a kind. Measured 12-31 by the #2482 check: 275 places (56 checks of a host class, 9 of a frame class, 137 comparisons with a connection or transfer name, 41 with a family name, 3 with a frame name, 28 hand-written applicable cells and 1 fact named after a kind), 167 of them in `src/otto` and 108 in `tests/conformance`. The committed list, `scripts/shrinking_rules_baseline.txt`, is the number that counts.
- An extension point stops halfway. A registered connection type can build a connection manager, but `SessionManager._open_transport_session` (`src/otto/host/session.py`, about lines 8545 to 8669) picks the session by three literal names (#600, #1059).
- One fact has several owners. Whether a line serves one client is decided in `host/telnet.py`, again from the term name in `host/unix_host.py`, and always "yes" in `host/embedded_host.py` (#1802, #2265).
- The tests can leave a kind of host out without anyone deciding it. 28 hand-written `applicable_cell` functions (333 lines) mix four reasons: a missing stimulus, a family name, a lab fact, a console's safety. The support matrix then prints `not-observable`: 107 of 414 cells, and 24 of 46 behaviours for each Zephyr profile.
- Some exclusions are false. The Zephyr vocabulary has no blocking command and no command that leaves a mark, while `kernel sleep` and `fs write` exist on the guests. `EmbeddedHost.mkdir` raises while the device has `fs mkdir`.
- Size, measured 12-31: `src/otto` 236,530 lines, the host package 79,327, `session.py` 9,632 (8,998 when the December plan was approved). Tests 777,550 lines, `tests/unit/host` 154,597, `tests/conformance` 33,476 in 80 files.

## 2. Goals

1. **One structure.** A host is a combination of parts. Each part has one owner and one public hook, and otto's own hosts use the same hooks as a project's.
2. **Facts, not kinds.** Code reads a named fact and never asks which class or registered name it has.
3. **Embedded on par with Unix.** Whatever a custom Unix host can declare or override, a custom embedded host can too.
4. **Overridable at two levels.** A whole verb, or the device decision inside it. Every host method that the CLI exposes can be overridden by a child class, and a child class of any shipped host class can be put to use.
5. **Nothing left out silently.** Every behaviour on every configuration has exactly one stated promise (section 7.3).
6. **Users can run the same checks** against their own host class.
7. **Cheap to extend.** A new behaviour is one definition. A new kind of host is a declaration of its parts. Neither needs a change to otto.
8. **Honest results.** "No answer" and "no exit code" are results of their own.
9. **Smaller where it consolidates.** Each step deletes what it replaces. The line count is a guide, not a gate.

### Not goals

- A rewrite. Public names and import paths stay.
- Support for a device that is not driven by text lines (a request and reply protocol). The command channel keeps a place for it and nothing more.
- More lab time per run.
- Another embedded system in the lab. The Zephyr guests, which differ in behaviour, are the embedded proof, plus one stock Zephyr 2.7 guest for "no exit code". (Maintainer, 12-31. A ready-made open source QEMU image that runs in the lab and on GitHub runners would be welcome, but none is planned.)

### It would be a failure, even if it works, if

- two systems existed side by side for long;
- describing a new device meant filling in a large table, when it should start from a handful of facts with safe defaults;
- the product judged itself in its own tests;
- parity for Zephyr were claimed and not measured;
- an existing lab file, `[host_preferences]` table or command line meant something else afterwards.

### Done when

- Three devices are added without editing otto, and the list of checks accounts for each by itself: an embedded device with no exit code (the stock 2.7 guest), a Unix appliance that lands in a vendor command line (a stand-in, section 7.6), and a connection type under a new name (a stand-in).
- The list of kind checks (#2482) is empty and its rules are absolute.
- No hand-written `applicable_cell` is left, and no `not-observable` cell is on the support matrix page.
- Astra's stopping rule holds: a new host declares its real differences through public hooks, every behaviour accounts for it automatically, and a new behaviour is one definition plus any new stimuli. After that, more reorganising needs its own proven benefit.

## 3. Constraints

- Python 3.10 floor. asyncio only, no threads. Events before timers. One decision, one place.
- Public imports, registration signatures and `Result` fields survive; a change in a result's meaning is made only where today's value is wrong, and is in the release notes.
- The documented layers of configuration keep their order and meaning (`docs/configuration/precedence.md`): credentials store, OS profile, inventory record, the host entry, `[host_preferences]`, the command line.
- Custom classes have parity with stock. Custom registration is core. `exec()` is a degenerate `run()`.
- Containers exist only on a remote host; the existing cases of a container on the built-in runner (tests, fleet) get an explicit ruling in step 6, not a silent change. Kernel modules only on remote hosts.
- No enabling patches on targets. The lab's Zephyr 2.7 firmware keeps its two patches (exit code, second-client crash); the stock guest is added beside it as its own profile.
- Completion of verbs and options comes from the cache and never loads the lab. Completion of a remote path is a separate, gated live feature (`cli/remote_completion.py`) and stays one. The completion shim and Typer's `--transfer` completer both offer the transfer choices of the target's cached declarations; today they are fixed to the Unix list (`cli/host.py`).
- The reservation gate, the named-hop check before a rebuild, scope, the SDK's dry-run refusals and the CLI's preview policy keep their behaviour, except for the defaults of a replacement body in section 5.8.
- Import budget and file-operation budgets hold. Test fixtures and documentation imports stay out of the product's start-up path.
- Each step lands as pull requests the maintainer merges. No long-lived branch.
- Lab time: the bed lane ran 3,420 s of a 3,750 s ceiling on 12-27.

## 4. Approaches considered

- **A. Keep fixing one by one, improve the tests only.** Cheapest. It cannot make a registered connection type executable or give a device without exit codes an honest result: those are structural.
- **B. Staged restructuring (chosen by the maintainer, 12-31).** The December plan with the restructure moved forward and the device axis added. Tests first, then one part at a time, each step landing alone.
- **C. Rewrite on a branch.** Rejected: 18 faults in eight weeks came from our own changes, and working cancellation, recovery, logging and identity behaviour would be at risk.

## 5. Product structure

### 5.1 Parts

| Part | Decides | Owner today, and the leak | Owner after | A project changes it by |
|---|---|---|---|---|
| Route | How the endpoint is reached (hops, a forwarded console server, a tunnel, a parent host); the bytes; one client or many; whether an opening can have a terminal; login prompt | `connections.py` registry, then `session.py` picks by three names; `telnet.py`, `unix_host.py`, `embedded_host.py` each answer "one client?"; the path to the endpoint is worked out in `remote_host.py`, `overview.py`, `tunnel/manage.py` and `link/protect.py` | A registered **term driver** that describes its facts and supplies a **route**: read, write, bytes left unread, terminal operations, stop, close, abandon. One route description serves the session, `describe`, tunnels and link protection. It contacts nothing, and keeps recursive hop validation, hop credentials, forwarding ownership and cycle errors. The actual ends of a live session, and fresh against live reachability, are separate questions asked of the device. | `register_term_backend` (extended) |
| Session core | The command engine on a route: framing, recovery, stopping, sharing, pooling, release | `session.py`, with the choice of session redispatched by name | The one owner of a session and its line (December layer 2). It turns a route into a command channel. Not a registry. | Not replaced by a project; it obeys the route's and the frame's facts |
| Landing | What otto lands in, and the ordered steps to the working shell | `landing_frame`, `session_setup`, login proxies; `specs.py` asks "is the landing a Bash frame?"; Bash resync fixed in `login_proxy.py`; session opening and interactive `login` each have their own order | One ordered sequence for both: prove the landing, follow the credential chain, switch to the selected user where required, run setup, enter the frame, and undo in reverse order. What a step needs is a fact of the frame it runs in. Raw landings and non-reentrancy stay. | `landing_frame`, `session_setup`, `LoginProxy` (the existing hooks, extended; no new registry) |
| Command frame | How a command is sent, where its output starts and ends, exit code or none, when a command is over, line room, quoting, how one command wraps another | `CommandFrame` (five stock frames), plus class checks in `session.py` and `sh -c` written in many files | The frame owns all of it, as facts and methods. Nothing asks which frame class it has. | `register_command_frame` |
| Tools and files | Which commands exist; file operations and what their replies mean; temp directory | `file_ops.py` (POSIX strings), `embedded_host.py` and `transfer/console.py` (Zephyr, with reply decoding in the transfer); `userland.py` measures tools for Unix only | One **file operations** interface that owns path rules, commands, reply decoding and errors. `EmbeddedFileSystem`'s registration is extended to supply both the command and the reading of its reply, and the POSIX set comes under the same interface. One evidence model for measured tools on every kind of host. | Register a file system; declare or pin tool facts |
| Identity | Accounts, elevation, switching user | sudo / su / none listed in six places | Registered elevation methods and one selection for commands and transfers (the December planner) | Register an elevation method |
| Life cycle | Soft reboot, shutdown, uptime, readiness; power | One reboot state machine in `host.py`; device decisions are private | The state machine stays. The device decisions are public. `PowerController` stays. | Override a public step; set a power controller |
| Transfer | How files move; what a backend needs before it may carry | `register_transfer_backend`; admission by `_CONNECTION_PROTOCOL` in `transfer/registry.py`; the console decision also in `run_context.py` and `unix_host.py` | Keep the registry. A backend declares what it needs: which account, its own file client or the session, a stage, path mapping, a second channel. Placement (the December contract) is separate from how a file command is spelled. TFTP is reserved and not built: it gets an issue and stays "not covered yet". Netcat has a contract of its own: a listener and a control command at once, witnessed readiness, who owns a direct or a forwarded socket, and bounded cancellation, reaping and release of the port. | `register_transfer_backend` |
| Services | Monitoring, coverage, kernel modules and embedded loading, container parenting, link impairment, external power, the protocol survey | Each asks for a host class (`labs/loader.py`, `docker_host.py`, `coverage/collect.py`, `survey/engine.py`, `monitor/factory.py`) | A fact says whether a host is eligible; a registered **provider** supplies the work (the parsers, collectors, loaders and impairers that exist today stay). A yes or no cannot supply an implementation. | Register a provider |

Behaviour that differs is a method of the part. A yes, a no or a number is a fact.

### 5.2 Facts

- A fact has a name, a type, a default, a validator, one owning part and one line of documentation. It is named after what the code needs to know (`reports_exit_status`, `serves_one_client`), not after a kind.
- **Two sorts.** A *declared* fact can be set from configuration. A *derived* fact is stated by a part's code about itself (a frame's `isolates_exec` follows from its methods); it is shown and read like any other and cannot be overridden apart from the code it describes.
- **Where a declared fact's value comes from**, lowest to highest: the part's default, the host class, the OS profile, the host's entry (the inventory record or the lab file, which overlap only on credentials), `[host_preferences]`, the command line. The first four are the order `release_quiet` has since #2480; the two above them are the layers `docs/configuration/precedence.md` already promises, and they keep applying to every value they apply to today. Nothing a lab file, a preference table or a flag means today changes.
- **The documented exceptions stay.** The first four levels govern ordinary declared facts. Credentials, the one thing the inventory record and the host entry both state, compose per login and protocol, field by field. A menu the entry writes without a pin removes the profile's pin. A pin is validated even when a preference wins. Only the eight option tables merge key by key; `console_options` keeps its prompt fallback and `snmp` is replaced whole.
- **One resolver**, serving every existing options path: the eight tables that merge key by key (`ssh_options`, `telnet_options`, `sftp_options`, `scp_options`, `ftp_options`, `nc_options`, `userland_options`, `reboot_options`), `console_options` with its prompt fallback, and `snmp`. It needs what `release_quiet`'s resolution does not have today: whether a key was stated at all, what an explicit null means, validation across parts, where a value came from, redaction of secrets, and when a value stops being valid.
- **The lab's declaration and the effective configuration stay two things** (`host/factory.py`): what the lab file says, and what applies after preferences and flags.
- **One resolved snapshot per host**: the validated construction path (`HostReadiness` / `HostBuild` in `host/construction.py`) produces an immutable record of the chosen parts and declared facts. It is rebuilt on an override, a copy, a replaced connection and a reboot. Live measurements, and what one call chooses (identity, session), are kept apart from it.
- **Where a value came from** is recorded once, by the mechanism `lab explain` already uses (`host/provenance.py`). `describe`, `probe` and `lab explain` read the same record. Today that record is opt-in and has no class, part or command-line layer: step 3 keeps the winning source of each snapshot fact on ordinary builds, extends the vocabulary of sources to defaults and overrides, and keeps the full explanation trace opt-in.
- **Measured values** carry what was measured, on what and when, and one of: measured, assumed, unknown, contradicted. This generalises the evidence model `userland.py` has today.
- A new device starts from little: what its connection type needs to reach it (for a console: its server, port and dial path), credentials and a frame. Every other fact has a safe default that makes otto refuse or ask, never assume. `probe` can start from less (section 8); a host that runs commands still passes the normal validation.
- **Step 3 has two halves.** (a) The resolver is extracted from what exists (`_merge_host_dict` in `host/factory.py`, `_effective_default` in `host/construction.py`); no second one is added beside it. It keeps distinct stages for the raw overlay, structural validation, preference selection, contextual validation and construction. It preserves `model_fields_set`, omitted constructor arguments, `Omit`, class default factories and the separate declaration from before preferences. It takes in the preference cascades and menu selection of `host/capability.py`, the console prompt fallback of `host/os_profile.py`, the embedded option adjustments of `host/embedded_host.py` and the wholesale per-call replacements of `run_context.py` (`_apply_option_overrides`). Differential tests cover each path. (b) The declaration of a fact (name, type, default, owner, documentation, source) is new. It is exercised on three facts through construction, copying and `describe`: `release_quiet`, `serves_one_client` and one frame property (`reports_exit_status`). It grows only as later steps need it. Line room is not a stored fact: it depends on the command, the opening, echo, restoring and who owns the line, so it is computed per command.
- **Every host has a snapshot from step 3 on.** All construction paths finalise the snapshot from the actual constructor values, the resolved parts and the effective options, after the family's own initialisation. A build from a spec also supplies its recorded sources. Direct construction preserves explicit arguments and the existing profile lookup. Copies preserve unchanged sources and record overrides. The snapshot of the runner or of a container needs no live connection and no running container. Step 6 then routes the runner and containers through the construction roles.

### 5.3 `describe`, `probe` and `lab explain`: one table

All three exist. `describe` reads configuration and contacts nothing. `lab explain` says which layer set each value. `probe` logs in and measures. They share one set of rows and one renderer: `describe` shows each part, each fact and its value; `lab explain` adds the layer; `probe` adds what the device said and whether the two agree. Each help text names the others. Step 3 appends a defaulted `facts` field to `HostOverview`, fills it in `host_overview`, and renders the facts, redacted, through `draw_host_block` at detail depth in `describe` and in the `lab show` tree. The reach graph stays as it is. The record's equality, depth and shared-rendering tests are updated and the captures regenerated. `lab explain` keeps its output until step 9, when the three move to the one renderer together; from step 3 on it reads the same record of sources.

### 5.4 Host classes and profiles are bundles

`UnixHost`, `EmbeddedHost`, `ZephyrHost`, `LocalHost` and `DockerContainerHost` stay as public names and constructors. Each becomes a named set of default parts and facts, as the BusyBox profile already is (`host/os_profile.py`). Zephyr's specifics leave `EmbeddedHost` and go to Zephyr's bundle. The family table (`MENU_CAPABILITIES` with `unix` and `embedded`) becomes data a bundle supplies. This is not a step of its own. In step 3 the class and profile layers of the resolver read today's field defaults and profile data, unchanged in form. Step 4 moves the complete ordered menu declaration, the impairer and its witness rule included, onto the host bundle; registration, spec validation, direct construction, preference selection and overrides all consume that declaration, and existing registrations inherit their class's. Step 9s changes the impairment provider and the eligibility decisions. In step 7 Zephyr's specifics leave `EmbeddedHost`.

### 5.5 The execution boundary

Names are illustrative. It follows the December layers: access owns bytes, the session core owns commands.

```python
class TermDriver(Protocol):
    def describe(self, ctx: TermContext) -> RouteFacts: ...
    def open(self, request: OpenRequest) -> AsyncContextManager[Route]: ...

class Route(Protocol):          # bytes: read, write, unread, terminal ops, stop, close, abandon
    ...

class CommandChannel(Protocol):  # built by the session core on a Route and a frame
    async def execute(self, request: CommandRequest) -> CommandOutcome: ...
```

- The session core builds a command channel from a route and a frame. `run` keeps a channel; `exec` borrows one for a single command through the same mechanism. `send`, `expect`, interactive login, setup hooks and application shells work on the route and the session, not through `execute`.
- The stock ssh, telnet and console types use exactly this interface. There is no private path for stock types.
- Stopping a command has its own outcome: the session recovered, the session is unusable, or the remote end is unknown.
- The seam addition (a second design document, #1821, checked in step 3s) writes out, before step 4 builds on them: who owns a route's bytes, a session's line and a stop's outcome; what is held, by whom and for how long on a one-line host (an application, a `login`, a switch, a placement, a transfer's listener, a named session); re-entry and competing tasks; cancellation during an open; close against abandon; rebuild; which loop owns what; release after a failure; who gets the bytes left unread at a handover; and the terminal contract below.

### 5.6 Terminal, nesting, containers

- **A terminal is a property of one opening**, not of a host or a connection type. Local commands use pipes while a named local session defaults to a terminal; a container's `exec` and `run` have opposite modes. The seam addition states, for unset, true and false: the user's commands and otto's own, `expects`, stdin, echo, line discipline, history and restoring them. The interactive handover (`host/interact.py`: bytes left over, resizing, the escape, logout) keeps its behaviour.
- **Nesting.** A shell opened inside another (a login shell in front of a vendor CLI) is a level with its own frame. An **application shell** is a level driven by its prompt: it has no frame of its own and reports no exit status of its own (`AppShell.exit_status` is `None` unless otto's frame on the level below can tell). `starts`, a failed launch, a broken state, interrupt, exit and the return to the enclosing prompt keep their behaviour. One rule hides otto's frame at every level.
- A container is a host whose route goes through its parent host. Its channel is parent-backed; its frame, tools and identity are the image's. `DockerContainerHost` inherits `RemoteHost`, as ruled (#1944); today it derives from `BaseHost`.
- The local route opens a process on pipes or on a terminal, and its file client is the local file system. Under a dry run it opens nothing.

### 5.7 Honest results

`CommandOutcome` separates how the command ended, the status the device reported if it reported one, and the cause of a failure. One function maps it to the public `CommandResult`, to `Results` and to exit codes. The table gives the result before parsing: only trustworthy, completed output is parsed, and a mismatch makes the result Failed, keeping the reported status and `retcode`, with exit 1 when `retcode` is 0. That holds for a completion without a status too. **The table is a proposal**: the December design leaves the one shape of each failure outcome to the maintainer, from the measured table of what each verb gives today (#2031; section 12). Two new public reads are added: how the command ended, and `exit_status` (`int | None`, the name `AppShell` already uses). `retcode` stays an `int`.

| Case | `status`, `is_ok` | `retcode` | New reads | SDK `exit_code` | Process exit |
|---|---|---|---|---|---|
| Finished, status N from a shell | Success when N is 0, else Failed. A parse mismatch keeps N and fails the result (exit 1 when N is 0). Unchanged. | N | finished; `exit_status` N | N | N |
| Finished, negative signed status from a device | Failed | the signed value, a real `-1` included | finished; `exit_status` as reported | the signed value (today `-1` becomes 255 and the failure text says "did not run": both are corrected) | its low byte |
| Finished, the frame reports no status by design (stock Zephyr 2.7) | Success, ok. Success here means the exchange completed; it claims nothing about a device return value. | 0 | finished; `exit_status` `None` | 0 | 0 |
| Finished, but the status is missing from a damaged reply | Error, not ok | -1 | `exit_status` `None`; cause: no status in the reply. "Finished" only where completion and the bounds of the output are proven independently. | 255 | 255 |
| Timed out | Error, not ok, `timed_out` true. Partial output and the diagnostic are kept. A zero budget can expire before anything is typed. Unchanged. | -1 | ended: timed out | 255 | 255 |
| The session was lost | Error, not ok, for a result that is returned. Today some losses in mid-command raise instead and some become timeouts (#1284, #1285, #2190); making them one outcome needs the ruling of section 12. | -1 | ended: session lost | 255 | 255 |
| END without BEGIN | Failed. Unchanged. | -1 | ended: never ran | 255 | 255 |
| The cumulative budget was spent | Error, `timed_out` true. Unchanged. | -1 | ended: never ran, budget | 255 | 255 |
| Refused before anything was sent | raises | | | | 1 or 2 |
| Dry run | NotRun, not ok; measurements stay unreadable. Unchanged. | -1 | ended: never ran, dry run | 255 | a successful CLI preview exits 0 |
| Cancelled | no result: the cancellation propagates after bounded cleanup | | | | |

- `Results` keeps its rule: the first status that is not ok, and that entry's exit code; zero when there is none.
- An application shell's commands are not in this table: they return a `ShellResult`, which has no `retcode`. An optional `expects` that does not match does not fail a command, as today.
- **A frame says whether a status is present.** Today `ZephyrFrame.extract_retcode` takes the last bare integer before END, so without the status line a command's own numeric output can become its exit code and output can be lost; and Bash cannot recognise its END without digits. The frame gets one unambiguous read for "a status is present". A custom frame's integer `-1` keeps meaning "unreadable" unless the frame says it reports signed statuses. A frame that reports none sends no status command and searches for no number; how it finds the end of the output is part of the frame.
- **Reader safety comes first.** Before the status-less frame is enabled, every reader that takes success as proof of a fact about the device moves to an independent reply decoder or witness, or refuses, or reports unknown. Without that, the embedded `exists` would report every path present, `ls` could return diagnostic lines as file names, and the console transfer would report every write successful. That part of step 7 is done in step 5; it covers `exists()`, `ls()`, `glob()` (#1669) and the userland probes. Only readers that do not infer a fact about the device from success may move afterwards (`exit_code`, `Results.exit_code`). `answered_nothing` feeds the userland probes. It and every other caller of `gave_no_exit_status` move first.
- Device statuses and process signals stay separate (`host/exit_status.py`). A custom session class that says nothing about the end is judged as today.
- Compatibility tests cover a custom frame that returns integers, a result built by hand, and a custom session class.
- The vocabulary's ban on a real `-1` (`tests/conformance/_vocabulary.py`) goes.

### 5.8 Verbs at two levels

- **The whole verb.** A child class that overrides a verb the CLI exposes keeps it on the command line (#2126). A method that is not overridden keeps all its marks. A replacement body defaults to the safe values: gated (the reservation check runs), scoped, no dry-run preview, and an output directory. It has a relaxation only when its own definition states it, because "this body contacts no host", "this body may reach other hosts", "this body is safe under a dry run" and "this body writes nothing" are promises about a body, and an override has another body. Otherwise a project's own `put` or `load` would run during a dry run. The presentation fields are inherited unless the override states them: the CLI name, the help line, the success message and the error-rendering mark. An override that states another CLI name is another verb to the user: it inherits neither the help line nor the success message, as today. The safe defaults apply whenever otto knows the host's class when it reads the command line; where the lab could not be read at that moment, the command of the first class that has the verb is used, as today, until #2488 settles that path. `cli_hidden` withdraws a verb. The decorator tells a field that was left out from one that was cleared on purpose. Admission with an empty scope stays the dispatcher's decision. All marks are resolved once, for dispatch, help and completion. The verbs with a dry-run preview today are `get`, `put`, `load`, `unload`, `write_file`, `describe`, `impair`, `impairments` and `repair`; the release notes say how an existing override keeps the behaviour it intended. This reverses the documented rule that `gate=None` inherits, and the release notes say so.
- **A whole `exec` override** takes on what `exec` owes: validation, identity, dry run and the result. Today the `exec` docstring forbids overriding it except for container delegation; the docstring and the guide change together. An override of the device step gets those obligations from the stock wrapper.
- **The device decision.** Where a verb contains a decision that depends on the device, that decision is a public, documented method, exposed once, on the host or on its part. Locking, validation and cleanup stay internal. Not every private helper becomes public.
- **Inventory**, kept by a test, by group: `exec` and `run` (`_run_exec`, `_exec_on_manager`, mode and elevation preparation, container delegation; `owned`, `_own`, `exec_input` keep their meaning; both taught private names keep working); `login` and `logout` (`run_login`, `run_logout` exist; reset, the dedicated line and the bridge are private); `reboot`, `shutdown`, `power` (issuing, uptime, the fresh, down and up probes, recovery; `_shares_one_line` belongs to the route's facts; the embedded `_soft_reboot` is not exposed as it is, because its dry-run behaviour is unsafe); `get`, `put` and the file verbs (selection, tree walk, directories, elevation, staging, ownership; command and reply hooks; flags a device ignores are accounted for); kernel modules and embedded loading; `stage`, `install` and the product verbs (the wave runner's barriers and the restriction on whole overrides stay); `probe`, the impairment verbs, `forget-key`, `describe`.
- **`describe`** gets a public step that builds its record, shared with `otto lab show`. It keeps `HostOverview`, depth and the promise to contact nothing. A whole override may change what it prints; otto cannot promise that an arbitrary override and `lab show` agree.
- **The shipped classes can be extended and used.** `ZephyrHost`, `LocalHost` and `DockerContainerHost` stop being final (decorators, `api/public.toml`, snapshots, the guide and the factories change together; whether a project may construct them directly is decided separately and stays as today). Being subclassable is not enough: the host class registry accepts only remote classes selected by `os_type`, the runner is built directly (`host/builtin_hosts.py`, and again in `host/power.py`), and containers and their placeholders are built directly in three places (`docker/compose.py`). Step 6 adds two reserved **construction roles**, the runner and the container, beside the names a lab selects by `os_type`. Each has its stock class as a lazy default. A project replaces a role from its init module, once per invocation, with the registry's explicit overwrite and its normal attribution; the replacement must derive from the stock class and accept what the factory passes; its capabilities are validated, and specs and profiles that do not fit it are refused. A replacement applies to every project taking part in the invocation. One container builder serves live hosts and both placeholder walks, and keeps empty placeholder ids, the source lab, copied metadata, the order of providers and the rollback of a replacement. `host/power.py` builds the runner through the same factory. Class discovery, the completion tree and the completion cache learn the roles; injected and declared container ids are cached, respecting a lab that defines its own `local` and ids that are ambiguous; a warm TAB shows the replacement's verbs, in preference to a stock class of the same name, and a cold TAB still imports no project code. A class per compose service is left out until someone needs it. Whether a host was injected by otto is recorded as such, not inferred from its id and class.
- **One verb, one meaning** (maintainer, 2026-12-31: "I'd like for a verb to have a consistent logical meaning for every kind of host"). A stock verb's CLI name, its one-line meaning, its options with their meanings and defaults, and its promises are defined once, in the stock wrapper. A kind of host supplies the device step: the commands, the carriage, the staging, the elevation and the decoding of the reply. An option that a kind cannot honour is refused by name before anything is sent; it is never ignored. A host that cannot do the verb at all says so by name. Measured 12-31: nine stock verbs have more than one definition (`exec`, `exists`, `get`, `load`, `ls`, `put`, `rm`, `shutdown`, `unload`). Only `load` differs in its options (`--name` is optional and cosmetic on a Unix host, required and the registered name on an embedded one; `--params` and `--delete` exist on Unix only; only the embedded one previews under a dry run). Options whose meaning differs or that are ignored: `--user` on `put` and `get` (a Unix host runs as that user, a container's `put` changes the owner and its `get` ignores it, the local and embedded hosts refuse), `--all` on an embedded `ls`, `--recursive` and `--force` on an embedded `rm`. The contract of each goes into step 2's list of behaviours; the one definition and the refusals are built in step 6, and the test over all verbs fails on a second definition of a stock verb (#2490). `load` and `unload` are the first to move (section 12).
- **One test over all verbs** drives the real command: listing, signature and option binding, the override called, dry run, the reservation check, help, completion and teardown, for each stock class's own verbs and each reachable branch.
- An overridden verb is judged by the same behaviours as the stock one.

### 5.9 What stays

`Host`, `BaseHost`, the checked registries, `HostSpec` validation, profile defaults, stateless command frames, the shared transfer machinery, the reboot state machine, `SessionSetup`, `LoginProxy`, `EmbeddedFileSystem`, the split between declared promises and measured evidence, and the console-release design of #2480.

Not built: a dependency-injection framework, a subclass per combination, one ever-growing capability class, a second registry where an existing hook can be extended.

## 6. Lint guards

- #2482 (built, in review): a Python `ast` check (`scripts/kind_checks.py`; its docstring is its contract) finds a check of a stock host class or frame class and a comparison with a stock connection, transfer, family or frame name, also through a name bound to one at module or class level and across imports. ast-grep rules find a fact named after a kind, and in `tests/conformance` a hand-written `applicable_cell` or a skip, and a Zephyr command outside its owner. `sudo` and `su` outside the code that owns elevation is #2485. Today's 275 places are a committed list, counted per rule, kind and file; no rule may count more places of a kind than `main` does.
- #2126 adds a rule that the verb markers are read only through the one resolver.
- Limit: the check follows names, not meaning. A local variable, a function's return, string building and `getattr` by name are not followed; the contract lists every such limit and review owns them. The accounting in section 7 is what shows parity.

## 7. Test accounting

### 7.1 One list of behaviours

Each behaviour (46 today) has a stable id, the public operation and options it is about, what it needs from a host, its control, and its text for the documentation. The rows of the support matrix and their texts are generated from it. The list is checked against the public surface: a new verb, option or backend without a behaviour, or without a stated reason for having none, fails. Step 2 adds this check. Its scope is not the whole CLI. It enumerates each shipped host class through `shipped_host_families`, its exposed methods and their actual CLI bindings, plus the host group's `--hop`, `--term` and `--transfer`. It reads `TERM_BACKENDS`, `TRANSFER_BACKENDS` and `FRAME_CLASSES` in a clean process, without loading a lab. It reads the elevation choices from `UserlandOptionsSpec` until step 8 gives them a registry. It includes the registered login proxies, session setups, file systems, binary loaders, power controllers and impairers, and is extended when a later step adds a provider registry. A project's own registrations are checked separately, against the runner's declared inputs. On its first day every verb, option and backend without a behaviour is entered as "no behaviour yet", pinned by identity; the pin only falls.

Behaviours that bundle several promises are split, so each can be judged alone: a timeout into the timeout itself, recovery, a witnessed stop and detached output; cancellation apart from them. A stimulus proves only what it is (a blocking command is not a witness that a process was stopped). New behaviours: file operations, reboot, switching users, parsing, exact output, redaction, the log label of a named session, every place a frame could leak to.

### 7.2 One list of configurations, and a route's identity

A **route** is one way of reaching one specimen. It has eleven ordered axes: the specimen (its element and host id, or a stable synthetic id); profile; host class; connection type; the ordered dial path or the parent; command frame; landing frame and setup hook; entry (including no command entry); login leg (the ordered account and proxy chain, and any independent transfer login); terminal request (unset, true or false); transfer backend. The actual terminal mode is an observation, not an axis. Each record also names its venue.

- **Each behaviour declares which axes it observes.** An obligation is identified by the behaviour's id and the values of those axes. The other axes are projected away, and the record says which representative was drawn. An option is not an axis: an option that a behaviour is about is part of that behaviour.
- **Routes of specimens** are generated from the lab's inventory by the product's own resolution of what each element validly offers. Local hosts, containers and custom classes are included; the container and FTP-jail routes that are measured and thrown away today are published.
- **Missing specimens** are found against an independent list of intended configurations. It is seeded from the registered classes, connection types and transfer backends, and supplemented by declared profiles, frames, landing and login variants, and the route facts a behaviour needs. Candidate combinations are validated and compared with the inventory after the behaviour's projection. Each missing combination is an outstanding obligation. A stand-in never fills in for a missing device.

### 7.3 Every pair has one promise, and a result beside it

The full list of obligations (behaviour × route) is generated **before and apart from** test collection, and compared with what was collected, what was selected, what completed and what is published. Projections (a command behaviour is not repeated per transfer backend) and sampling are recorded separately, so neither can hide an omission.

**Promise**, exactly one per pair:

| Promise | What backs it |
|---|---|
| Works | A test of the behaviour |
| Refuses | A test that the refusal names what is missing and comes before the requested operation or the carriage of its payload. A refusal that can be decided without contacting the device comes before any contact. |
| The device cannot | A check that tries it on the device and fails, beside a control that shows the check itself works; or configuration evidence verified independently |
| Does not apply | An audited structural reason (stopping a container on a device that runs none). Outside every count. |
| Not covered yet | An entry with its reason: no stimulus yet, no specimen, unsafe to try, probe inconclusive, not explained yet |

**What was observed** is recorded apart from the promise and the verdict, with its evidence: the behaviour happened, it was refused (with the December class of the refusal, its reason and the evidence that class requires), the option was ignored, the reply was lost. A refusal that is not classified yet waits for a ruling and has a falling pin of its own. A call accepted against the guarantee carries an open issue. A refusal that failed could have run the command, ignored the option or lost its reply, and each needs a different repair. An option that is ignored against the guarantee is a failure.

**Result** of the last measurement, for the first three promises: held; failed with a known issue (strict); failed and new; passed where a failure was expected; the instrument failed; not measured yet. A failed instrument is never turned into "the device cannot".

**Outstanding** is every pair that applies and has no valid evidence yet: not covered, not measured, sampled away, missing its control, or measured by an instrument that failed. None of those discharges an obligation. Measured defects are counted separately. A behaviour is checked on a profile only when every route it requires is checked.

- A pair with no promise fails the build. A "cannot" that the device contradicts fails.
- **Outstanding obligations are pinned by identity as well as by count**, so one newly missed route cannot stand in for one newly tested route. The pin only falls, except by a reviewed addition when a new behaviour or profile enlarges the list.
- What the page's words mean is computed from routes as today (works, varies, broken, partly broken, `x only`), with partial-device counts, dates, controls and issue links kept.

### 7.4 Needs replace the hand-written functions

A behaviour states what it needs as named facts and stimuli ("a command that blocks", "an effect that can be read back", "a second client", "accounts", "an exit status"). A configuration states what it offers, once. Whether a pair is asked is computed, and "not asked" always names the missing need. The 28 `applicable_cell` functions go. Named sessions become a real entry of their own.

### 7.5 The test does not ask the product whether the product is right

What a lab configuration is and offers is declared on the test side. Expected values come from that declaration and from independent witnesses (output, identity, state, bytes). The product's own fact for the same thing is one of the things tested against it. Same-cell positive controls, strict expected failures bound to an issue, and frame-leak detection stay.

### 7.6 Where it runs, and what it costs

- The accounting itself runs without hosts, in every pull request.
- **Three stand-ins** are routes like any other: every behaviour accounts for each of them, and every applicable one runs, with lost replies, cancellation, fragmented output, negative statuses and missing commands.
  - A Zephyr board (`tests/_fixtures/zephyr_board.py`).
  - A Unix appliance that lands in a vendor command line: its own prompt and frame, registered as a project would register them; a small command set with no POSIX tools and no temp directory; its own way to elevate; file operations on a few paths only. It is not a restricted POSIX shell, which otto refuses to start a work shell in. The point is a device where commands work and nothing POSIX may be assumed. It starts with a stock transport, a direct login and a registered vendor command frame, and ordinary commands are exercised at once. What then fails is bound to its step as a strict expected failure with an issue: vendor reboot and readiness to step 6, vendor file operations and tool discovery to step 7, vendor elevation, switching and a proxied landing to step 8. A transfer that needs a tool the appliance lacks must refuse. The stand-in supplies no POSIX compatibility commands to make a check pass.
  - A connection type under a new name. It is a strict expected failure until step 4 makes it work.
- **The stand-ins run in a job of their own on every pull request**, hostless, with no sampling. Step 1(c) measures its time; if it is too long for a pull-request check (more than about ten minutes) it is split by stand-in. The nightly hermetic lane keeps its sampled draw of the other cells. Step 1(c) adds a hermetic stand-in space that can be selected by itself, declares its selector in `tests/_ambient_env.py`, and runs it with `OTTO_CONFORMANCE_CELLS=all`. Collection uses the obligation list to include every behaviour that can run and to account explicitly for every empty domain. Results from stand-ins are never shown as measurements of a device: they are not in the page's grid, and the page says in one sentence how many behaviours the stand-ins check on every pull request.
- The real devices run on the bed as today. **Lab time:** step 1 measures lock occupancy and what shared openings would save. Step 2 first groups compatible observations inside one pytest item, one fresh opening and one frame-capture window; each observation keeps its own verdict, control, expected failure and evidence; a failed opening or an aborted group gives no passing evidence to the observations that did not finish; isolation tests keep their own openings. Only then does it add behaviours and ask the Zephyr pairs. What still does not fit under the lane's ceiling stays outstanding and visible; raising the ceiling is the maintainer's decision (section 12). State is never shared across isolation tests.
- **The reboot behaviour never reboots a test VM.** It runs on the stand-ins in every pull request (a stand-in that goes down and comes back). The sole device target is `ubu2404-qemu`, the Ubuntu 24.04 QEMU guest behind `test4` in the `chaos` lab. Its existing nightly `make chaos` reboot scenario supplies the observation and the control. Step 2 adds this reboot-only specimen, and a path for its dated evidence into the collation and the reviewed refresh. The ordinary conformance partitions neither reboot it nor erase its evidence. A profile with no guest that may be rebooted shows "not covered yet: no specimen that may be rebooted".
- An independent witness declares, per firmware, which of its answers mean yes, no and cannot tell (the dry-run check assumes today that "absent" is exit code 1). A stock 2.7 route never opens a second client, not even for a control: that crashes the unpatched firmware.

### 7.7 The support matrix page is where it is published

`docs/architecture/support-matrix.md` is rendered at every docs build by `scripts/render_support_matrix.py` from `schemas/support_matrix.json`. The test fixture writes the axes and the not-yet-measured entries; only the collation writes measurements, from bed runs; the release refresh and the reviewed downgrade path stay. That page stays the one place the maintainer looks.

- **After step 1:** the five promises replace `not-observable`. A cell whose exclusion has no recorded reason yet shows "not covered yet". The grid gains, per profile, how many behaviours are checked and how many are outstanding.
- **Through step 2:** those cells turn into works, refuses or cannot as each gets its evidence.
- **The file's format and the observation format change together** (record names, manifests). Observations and exclusions on different routes of one element are both kept (today the collation discards the exclusion and the fixture forbids the overlap, #2044). Every positive route carries its passing control.
- **The downgrade check** compares route by route and promise by promise. A behaviour that worked and is now a correctly tested refusal is a loss of capability, and is reported even though both tests pass. The same rule applies to each hosted partition.
- **Existing measurements migrate only where their route can be identified.** The rest become "not measured" and keep the record of where they came from. Measurements merge route by route, without erasing sibling routes that were not drawn. A reviewed removal or renaming needs an explicit mapping.
- **The other generated pages move with it.** The renderer reads the `applicable_cell` functions today, both to validate the grid and to write the command pages; both change to the declared needs, and the committed family and command pages are regenerated in the same change.
- **A pull request that changes the list of behaviours** adds its rows as not measured; the measurements arrive with the next refresh from a bed run. A pull request that changes behaviour shows its candidate evidence on the pull request.
- **CI publishes nothing.** It verifies the structure (every pair has a promise, the pins did not rise, no route disappeared) and compares each partition's own routes with the baseline from before the change, passing routes inside broken cells included, so that a changed candidate file cannot supply its own baseline. It does not reproduce old verdicts.
- The page's statement that CI has no bed is out of date since the bed runs on GitHub runners, and is corrected.

### 7.8 Unit tests

Step 1 measures how much of `tests/unit/host` repeats one behaviour per kind of host or connection. As a part gets its owner, its tests move to the part and are written once. A per-kind repeat is deleted only when the change names what covers it now. `make coverage` stays the release certificate.

### 7.9 The public runner

The behaviours, their assertions and the runner's inputs live in `otto.testing` from the start (`src/otto/testing` holds the structural checks today and is not on the product's start-up path). A behaviour is a plain async function over the runner's inputs: it imports nothing from the test tree and nothing from pytest. A thin pytest plugin in `otto.testing` turns the list into test items.

- **The inputs**, defined in step 1(c): how to open a host (a fresh opener per test), its declared facts, safe scratch resources, cleanup, its stimuli with the independent expected replies, its controls, and a way to add behaviours.
- **Step 2 moves each behaviour there** as it gets its declared needs. otto's bed (`tests/conformance`) keeps only what is the lab's: its inventory, its stimuli, its expected replies, its openers. Each move updates `otto.testing`'s exact dependency list in `tach.toml` in the same pull request. The plugin is loaded explicitly. The existing synchronous instance checks stay outside the async behaviour loop.
- The existing structural checks (`otto.testing.conformance_host`) stay. The kit covers 3 of 46 behaviours in part today.
- Step 10 documents and publishes the runner. It moves nothing.

## 8. Probe

`probe` exists on every host class today; for embedded, local and container hosts it runs the protocol survey only. It is extended, keeping `user`, `scan_ports`, the isolated measurement, the pin it prints, exit code 3 on a contradiction, and `--dry-run --probe` touching the connection only.

Each part brings its own probe, and `probe` climbs a ladder. Each rung needs only what the one before established.

| Rung | Needs | Finds out |
|---|---|---|
| 1. Route | What the chosen connection type needs to reach the device (for a console: server, port, dial path), credentials | Whether it answers; login prompt or straight to a shell. Echo, line endings and the landing are reported only where they were observed, otherwise unknown: an ordinary connect negotiates echo and may type credentials. |
| 2. Command frame | A landing the user has declared safe to type on | The prompt; which registered frames fit (a frame may bring a harmless fingerprint; frames that cannot be told apart, such as ash and bash, are reported as candidates); exit codes or none |
| 3. Tools and files | A working frame | Which commands exist; file commands; sudo or su; reboot and uptime commands |
| 4. Stimuli | Rungs 2 and 3 | A command that succeeds, one that fails, one that blocks, one that leaves a trace |

- **A discovery input is not a host.** Today a bare embedded host must already name a working frame, and a console its server and port. `probe` therefore accepts the chosen driver's smallest description of the endpoint, credentials, and whether the landing is safe to type on. That is not yet a valid host for commands, and `probe` may return an incomplete configuration; a host that runs commands still passes the normal validation.
- **It stops before typing into a context it does not know.** A raw landing can be a boot menu, where a typed command changes the device.
- The result is a proposed block for the lab file with each value marked measured, assumed or unknown, and the questions it could not answer. Absence is "none of the known candidates worked", not proof. A line length that worked is a lower bound, measured only on request. Risky probes (a second client on a one-client console, long lines, anything that writes or reboots) are off by default.
- The behaviours of section 7 verify what the probe proposed.

## 9. Order of work

All of it is on milestone 0.24.0 (maintainer, 12-31). The ten steps are the order the maintainer approved; each is a group of pull requests that are tested and landed one by one.

| # | Step | Pull request groups | Product code | Issues |
|---|---|---|---|---|
| now | Override fix, lint rules | | #2126 only | #2126, #2482 |
| 1 | Honest accounting | (a) the obligation list apart from collection, route identity, the new record and file format, route exclusions kept, the downgrade check per route and promise; (b) the page with five promises and counts, container and FTP-jail routes published; (c) the runner's inputs in `otto.testing`, the three stand-ins and their pull-request job; (d) the session and terminal record; (e) the measurement of repeats in the host unit tests; (f) the measurement of lock occupancy and of what shared openings would save | none outside `otto.testing` | #2044, #1820 |
| 2 | Behaviours state their needs | Shared openings first; then: the 28 functions go and each behaviour moves into `otto.testing`; "cannot" is checked; the false Zephyr exclusions are asked; bundled behaviours are split; new behaviours; the check of the list against the public surface; the session and terminal contracts | none outside `otto.testing` | #2368, #1824 (contracts) |
| 3 | Facts get one home | (a) the resolver extracted from today's merge; (b) the fact declaration on three facts, a snapshot for every host, `facts` in `HostOverview` shown by `describe` and `lab show`; copy and constructor checks | (a) moved, no outcome changed; (b) new, additive | #2413 |
| 3s | The seams, checked | The seam addition is a second design document, written and reviewed right after this one and before any plan for step 4 (it can be written from the code and the December text). Step 3s checks it against the record of 1(d): the combinations of terminal unset, true and false across users, hooks, proxies, handles, `expects` and otto's own commands, and today's outcomes of the selection order. A contradiction reopens that clause. Actual stop effects, channel availability, container entry and the hand-back of a line need evidence from devices, not from stand-ins. | none | #1821 |
| 4 | The route has one owner | (a) the move, proven differentially: term driver, route, session core; every consumer of one decision moved together (menu filtering, command sizing, probe, login, retries, teardown, the netcat console decision); (b) the fixes, each observable: a new-name type works, a one-client telnet line opens no second session, the embedded survey reaches the real console; routes through a parent that is not ssh; named and application sessions on a one-line host; stable refusal codes with a common base and compatible exception types, and admission under a dry run | (a) moved; (b) changed | #600, #1802, #2265, #2371, #1824 (refusals, session choice), #1826 (parent routes, one-line sessions) |
| 5 | Honest results | The outcome type; the mapping of 5.7; reader safety first, then the status-less frame; the other readers one by one; stopping a container and exact output; the stock 2.7 guest as its own profile | changed, reader by reader | #2031, #1068, #1605, #1669, #1200, #1826 (container stop) |
| 6 | Verbs at two levels | The inventory test; public device decisions by group; shipped classes extendable; the two construction roles; the container host inherits the remote host; `describe`'s public step; the test over all verbs; the inventory of which verbs decide identity for themselves; the ruling on containers whose parent is the built-in runner | small | #1944, #1827 (inventory) |
| 7 | Files and tools as a part | The file operations interface with reply decoding; Zephyr's specifics out of `EmbeddedHost`; embedded file verbs where the device can; tool evidence for every kind; transfer declarations, placement and `~`; `mkdir` and destination directories that are missing; transfer timeout, partial batches, cleanup and progress; the netcat contract | moved, then gaps filled | #1825, #1805, #2366, #2367, #1826 (placement) |
| 8 | Landing and identity | One sequence for session opening and login; elevation methods registered; the planner moved differentially, then its fixes; the verbs of step 6's inventory moved to ask it; a container's identity; `login` on the local host; terminal gaps (local, application shell, hooked and proxied sessions); the pending rulings on root work inside a block and on `--user` from the dispatcher; the refusal migration of #1824 completed: every refusal carries the facts of its call and none is left unclassified | as December | #1822, #1823, #1824 (identity), #1825 (terminal), #1827, #1837, #1826 (container identity) |
| 9 | Probe for every part | The ladder and the discovery input; `probe` shows the shared table; embedded hosts get more than the survey | new | |
| 9s | Services read facts | (a) the move: monitoring, coverage, modules and loading, container parenting, impairment, power take eligibility from facts and the work from providers; (b) the impairment faults, each fixed observably; how an expiry is kept is designed first (#2487), and an expiry on a container follows that design | (a) moved; (b) changed | #2405, #2418, #2423, #2466, #2484, #2486, #2487 |
| 10 | Publish and finish | Publish the runner; the three proof devices pass; temporary adapters removed; the kind list is empty | publication and removals only | |

- Steps 1 and 2 change tests, the accounting, the publication tooling, generated documentation and `otto.testing`, and no behaviour of the product, so step 3 can start once step 1(a) is in.
- Steps 4, 5 and 6 share code (`session.py` builds the result; `host.py` chooses how a command runs and exposes its hook). Their shared interface is fixed in 3s first. After that, 5 and 6 can run beside 4(b); the parts of 6 that concern `exec` wait for 4 and 5.
- #2447 is a fixture issue and #2476 has no established cause; both stay ordinary issues. #2445 is assigned when its cause is known.

### Rules for every step

- It lands alone, with characterisation tests written before behaviour moves.
- A pull request marked "moved" proves with a differential test that no outcome changed; it leaves the support matrix as it was.
- It deletes what it replaces in the same pull request.
- It reports the kind list's totals and the lines removed and added. Not every pull request has to lower them.
- A pull request that changes behaviour shows its candidate evidence on the pull request; the page's measurements change at the next refresh.

### Between steps

A conformance fix names the question it answers, lands in that question's owner, and brings its behaviour asked of every profile. Where the owner does not exist, making it is the fix. One is fixed singly, ahead of its step, only when a user is blocked.

## 10. Risks

- **Our own changes break things.** Steps are small; behaviour is pinned before it moves.
- **Circular tests.** Section 7.5.
- **Stale measured facts.** A pinned fact carries when and on what it was measured; `probe` verifies it.
- **Result meaning.** One mapping (5.7), with every changed value listed in the release notes.
- **Moving session ownership while a cancel is in flight.** Step 4(a) keeps the existing cancellation and recovery tests green before and after each move.
- **Stand-ins carry our assumptions.** The stock 2.7 guest and the differing Zephyr guests are the check on them.
- **The seam addition can be wrong where it was written before the record.** Step 3s is its check; a contradiction reopens the clause before step 4 builds on it.

## 11. Left to the plans

- The exact shape of a fact's declaration and of the snapshot.
- The public names of the device decisions, group by group.
- The support matrix file's next format in detail, and how today's `not-observable` cells are first written (as "not covered yet" with their old reason text) before evidence reclassifies them.
- The stock 2.7 guest's place in the bed (ports, images, lanes).
- How much of the vocabulary (73 fields) a project must supply before the runner is useful, and how much rung 4 of the probe can fill in.

## 12. Decisions that are the maintainer's

None of these blocks this document. Each is asked when its text is written.

Decided on 2026-12-31:

- **`as_user()`** (first row): the task's, not the host's. The block gets a shell of its own where the host can open another, on the connection otto already has wherever the transport carries more than one shell, and it reserves the shared line where the line serves one client. December's order of getting in as a user is unchanged ("as_user should stay as it was. No change."). The seam addition, clause 8, has the decision in the maintainer's words.
- **One verb, one meaning** (section 5.8) is a rule of the design, and `load` and `unload` move to one definition common to every kind of host ("Let's move to your new load definition that is common between all types"): they stay the runtime operation, bring a piece of code into the running kernel or runtime and take it out by name; `--name` is optional everywhere and defaults to the file's stem; an option a kind cannot honour is refused by name; a host with no loader refuses by name (#2490, step 6).
- **Container impairment lands without an expiry** (#596): an expiry on a container is refused by name, and how an expiry is kept is designed as its own item (#2487) in step 9s, for every kind of host: the faults are in the mechanism `main` has for all hosts, and containers only exposed them.

| Decision | Where it arises | The trade |
|---|---|---|
| Does `as_user()` belong to the host (today: the host's kept session is switched when the block is entered) or to the task that entered it, with the switch made when a call first needs it? | The seam addition | Isolation between tasks against code that relies on the switched session's state being shared. The December design names what breaks. |
| Root work inside a block, and `--user` offered by the dispatcher on the verbs built from the operations (December ruling 7, not yet accepted) | Step 8 | Listed in the December design under "Breaking changes". |
| Containers whose parent is the built-in runner (tests and fleet cases exist) against "containers only on a remote host" | Step 6 | Refuse them, or state the exception. |
| Refusals still marked unclassified on the page | Steps 1 and 2 | The maintainer rules on real rows (December ruling 4). |
| Whether the stand-in job blocks a pull request | Step 1 | A separate workflow while it is advisory, or a job of CI when it blocks. A failing CI job already prevents the automatic `local-gate` status. |
| The conformance lane's ceiling (4,500 s), if shared openings do not make room for step 2 | Step 2 | More lab time per run against pairs left outstanding. |
| The one shape of each of the five failure outcomes (ran and failed, timed out, connection lost, refused, absent); whether `exists`, `ls` and `glob` raise; what the next call does after a lost connection; what an embedded command returning -1 reads as | Before steps 4 and 5 | Ruled from the measured table of what each verb gives today (#2031). Section 5.7 is the proposal that goes with it. |
| The one result of a `put` onto a file that exists, for root and for anyone else, across backends and ways in: permissions, ownership, mode, links, an interrupted write | Step 7 | Writing in place against replacing the file; the measured cost of each is shown first. |
| What December's revision 18 left open, each before the contract it touches: whether trace lines a user turned on are part of a command's value; sudo's prompt line (#1981), an empty batch (#1876), an `expects` pattern against otto's end record (#1682); patterns in a remote path and `~name` (#1722, #1830); a relative path on an embedded host with a mount (#1835); whether a missing destination directory is refused or created with the file inside it (#1805); whether one ssh cut on the bed joins the conformance lane; two sources with one name (#1670); whether #1448 is planned; a reserved session name (#1706) and a close that undoes proxy hops (#1388) | Steps 2, 5, 7, 8 | As the December design states each. |

## 13. Points still open between the reviewers

See the review log.

## 14. A builder's questions, and the author's calls

A fresh reader was asked what it would still need to plan from this document. Nine questions; each is answered in the text above. These are the author's calls, for the maintainer to check:

1. **What identifies a route** (7.2): eleven route axes, projected per behaviour, and an independent list of intended configurations against which missing specimens are found.
2. **Where the behaviours live** (7.9): in `otto.testing` from step 2 on, as plain functions with no import from the test tree or from pytest. So steps 1 and 2 add code to `otto.testing`, and step 10 only publishes.
3. **What step 3 moves** (5.2): the existing merge becomes the one resolver, with outcomes unchanged; the fact declaration is new and starts with three facts; every host gets a snapshot.
4. **What gives when step 2 does not fit the lab lane** (7.6): shared openings first; what still does not fit stays outstanding; the ceiling is the maintainer's. The reboot behaviour never reboots a test VM.
5. **What the second stand-in is** (7.6): a Unix appliance with a vendor command line where commands work, not a restricted POSIX shell.
6. **Which outputs change in step 3** (5.3): `HostOverview` gains `facts`, and `describe` and `lab show` print them; `lab explain` changes in step 9.
7. **Where the stand-ins run** (7.6): in a job of their own on every pull request, unsampled, not on the page's grid.
8. **The check against the public surface** (7.1): step 2; host verbs, their options and the registered backends.
9. **Bundles** (5.4): no step of their own; steps 3, 4, 7 and 9s each do their part.

