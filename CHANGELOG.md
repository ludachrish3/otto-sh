# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.23.0] - 2026-12-11

### Added

- **tunnel**: a carrier sets how many ports one add takes; ssh takes 32 (#1952)
- **tunnel**: an ssh carrier that forwards over SSH local port forwarding (#1952)
- **result**: Results.gather runs awaits concurrently and aggregates them
- **fleet**: an all_remote_hosts() walk yields the fleet typed RemoteHost
- **cov**: say why a .gcno cannot be read, with its version and byte order (#1859)
- **cov**: log why the unit tier drops a product's source files


### Changed

- **cov**: gcovfile reads strings and the header length from gcovformat


### Documentation

- **spec**: otto_kmodcov on kernels 2.6.16 to 2.6.31, proven on booted guests (#1956)
- **tunnel**: a docstring first line Sphinx reads as prose, not a type (#1952)
- **tunnel**: spell out keepalive messages (#1952)
- **tunnel**: the ssh carrier, its requirements and when to choose it (#1952)
- **spec**: ~ in a transfer's path is a home, on every backend (#1800)
- **spec**: the command frame never reaches a person, an app shell works on every session and host, and the lab declares its proxy users (#1800)
- **host**: pages say what otto does when a call names a user, from a record of every verb on every kind of host (#1818)
- **spec**: one place for each decision about how work reaches a host, and as whom (#1800)


### Fixed

- **tunnel**: a failed add's rollback waits for the processes it killed to exit
- **logging**: every line of a multi-line log record carries its time and level
- **tunnel**: the ssh carrier's login check proves the hop may forward (#1952)
- **host**: a password otto types at su's or a login's prompt waits for the flush that may follow it (#1898)
- **transfer**: accept GNU md5sum escaped filename records
- **transfer**: reject short console hexdumps
- **test**: fail listings whose marker expression selects nothing
- **test**: validate stability threshold percentages
- **options**: keep class variables out of command options
- **gate-scope**: list the apt helper's test among the workflow readers (#1598)
- **ci**: read apt-cache output whole, not through an early-exit pipe (#1598)
- **docker**: a deployment render leaves no empty otto-adapter directory behind
- **cli**: help keeps otto's width default under a forced terminal with TERM=dumb
- **host**: a pooled exec session otto stopped on purpose is closed at DEBUG, not WARNING
- **cov**: StringOverrunError is OttoError-rooted; docstrings build clean
- **suite**: otto test no longer warns that `ctx` and the session monitor fixture are deprecated under pytest 9.2
- **cov**: run timestamps read as one formatted line in the coverage report
- **session**: one call at a time on a session, whatever the transport (#1901)
- **docker**: remove staging the login cannot delete as root when docker cannot (#1895)
- **host**: a container's session gives its programs a dumb terminal, as every session does (#1889)
- **BREAKING** **host**: a login proxy's readiness probes no longer reach the console or the logs (#1888)
- **options**: a dataclasses.field(default_factory=...) field is an optional flag
- **result**: a failing Results with no msg names its failed commands
- **logger**: WARN and CRIT print in their colours on the console
- **cov**: pass through source bytes that are not UTF-8, now and in history (#1861)
- **host**: put and get over scp into a missing directory no longer land the file as the directory (#1842)
- **cov**: a big-endian target's coverage is read, notes and data alike (#1854)
- **cov**: a report opened from its index.html lands on the coverage root (#1838)


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix


## [0.22.0] - 2026-12-08

### Added

- **BREAKING** **cov**: capture coverage by running gcov directly, without lcov
- **coverage**: a unit tier's product build dirs accept glob patterns (#1755)
- **monitor**: timed and headless runs, and a JSON export (#682)
- **link**: a link end with no interface is placed on the interface its route names
- **skill**: agent skills for developers who use otto
- **link**: an interface otto depends on is impaired behind a guard, not refused
- **link**: otto works out which traffic an interface must keep unimpaired
- **host**: a term reports the two ends of its session
- **link**: a whole-link impairment's netem root carries otto's handle
- **BREAKING** **fleet**: a host walk that selects no host yields nothing
- **BREAKING** **link**: otto impairs only hosts marked netem_capable
- **host**: a named session's log lines show its name beside the host's
- **test**: otto test --all runs every test
- **BREAKING** **host**: opening a session name that is already open is refused
- **install**: products and dev tools take install_dir, and kmod products and tools keep their .ko
- **host**: otto host load keeps the .ko unless --delete
- **host**: an application's exit status is read after its block, and the leave waits for it to end instead of probing
- **host**: an application's launch line is its environment, the application and its arguments, quoted by otto
- **BREAKING** **host**: an application's cmd() output follows the command output contract, as run()'s does
- **BREAKING** **host**: an application shell is constructed on a session or a host and used in async with
- **BREAKING** **host**: an application's `cmd()` is read and logged like a command: the line once, output as it arrives, no echo and no prompt
- **install**: --list-products shows each product's install wave
- **tunnel**: `otto tunnel add --port 8080,10000-10010` adds one tunnel per port as one burst (#1619)
- **BREAKING** **tunnel**: `otto tunnel add --exist-ok` returns a tunnel already up when every setting matches, and `--ensure` rebuilds it when degraded (#1621)
- **BREAKING** **install**: products install in waves by `install_order`, across hosts at once
- **host**: reading `value` on a command's result warns that it goes in 0.23.0, and otto's own code reads `output` and `parsed`
- **BREAKING** **host**: a command's result has `output`, `parsed` and `raise_for_status()`, and `run()`, `exec()` and `ShellCommand` take `parse=`
- **cov**: `[coverage.report] fail_under` fails `otto cov report` when coverage is below a floor
- **schema**: `otto schema export` writes a schema for the user settings file, `[[lab.sources]]` included
- **test**: `--list-markers` lists each project's own markers, and pytest's and its plugins' once
- **log**: a run's output directory holds a `command` file with the otto command line as entered
- **host**: `otto.host.staged_path` and `staged_file` name a product's staged file, and the docs examples use them
- **BREAKING** **host**: `async with host.open_session(name)` opens a session and closes it when the block ends


### Changed

- **tunnel,link**: the tunnel and link checks read every host at once; traffic probes still run one at a time (#1618)
- **link**: otto link --help no longer loads the impair machinery
- **link**: impair, clear, read and restore work on one interface at a time
- **cli**: one function words the "reservation backend unavailable" line for `otto reservation` and every lab command


### Dependencies

- **deps-dev**: bump knip from 6.45.1 to 6.50.0 in /web
- **deps**: bump astral-sh/setup-uv from 10.3.3 to 10.4.2
- **deps-dev**: bump @types/react
- **deps**: bump the routine group across 1 directory with 14 updates
- **deps-dev**: bump monocart-coverage-reports in /web
- **deps-dev**: bump the commitlint group across 1 directory with 3 updates
- **deps-dev**: bump the vitest group across 1 directory with 2 updates
- **deps**: bump actions/setup-node from 7.1.0 to 7.2.0
- **deps-dev**: bump ruff from 0.17.5 to 0.17.6
- **deps-dev**: bump @biomejs/biome from 2.6.7 to 2.6.9 in /web
- **deps**: bump the routine group across 1 directory with 5 updates
- **deps-dev**: bump cross-spawn from 7.0.6 to 7.1.2 in /web
- **deps-dev**: bump ty from 0.0.102 to 1.0.0
- **deps**: Dependabot's routine groups are named for what they hold: routine-runtime, routine-dev and routine-web


### Documentation

- **specs**: docker container identity — --user and --sudo pick the docker exec user, and app shells open as their user (#1788, #1793)
- **spec**: capture coverage by running gcov directly
- **spec**: a unit tier's product build dirs accept glob patterns (#1755)
- **tests**: word the shared-bed cleanup scan as its own gate
- **spec**: otto monitor runs for a set time, without a dashboard, and exports JSON (#682)
- **install**: list the system tools otto runs, with minimum versions
- **spec**: agent skills for developers who use otto
- **spec**: the old userland accepts the guard's forms (#596)
- **spec**: an empty host walk yields nothing; allow_empty=False refuses it (#1617)
- **spec**: a named session's log lines show its name (#1591)
- **spec**: a session name is one session at a time (#1589)
- **spec**: products and dev tools take an install_dir; the staged file moves there (#1647)
- **host**: a how-to for driving an interactive application
- **spec**: products install in layers and waves by `install_order` (#1612)
- **spec**: design for one engine behind commands and application shells
- **quickstart**: each track's four kinds of option drive its own tools on the lab, and kmod's every-command flag becomes the module's insmod parameter (#1506)
- the "I want to…" page links the coverage floor from "Collect coverage" (#1453)
- **search**: the search box, its Area filter and its results read clearly in light and dark mode, and follow the theme's own dark-mode toggle (#1624)
- the "I want to…" page answers project, multi-project and environment tasks, and the options guide says where a flag's value comes from (#1543)
- **docker**: the first-deploy page answers what a newcomer guessed at, and each Docker page links the parent's creds rule (#1524)
- **install**: an air-gapped project's `environments` names the machine type (#1588)
- **spec**: design for an AppShell that notices at once when its launch fails or its app exits
- **cli**: CLI Reference lists only the commands, and every other CLI page moves under CLI topics (#1483)
- **extend**: every extend page opens with a lead line saying what it is for and where to go instead (#1429)
- **spec**: design for impairing an interface on a host, and links through it
- **spec**: design for removing docker staging that holds files the login cannot delete
- **cli**: every CLI page opens with a lead line saying what it is for and where to go instead (#1429)
- **contributing**: every pull request that adds or changes a user page runs a findability study on the tasks it touches
- **contributing**: a repeatable findability study measures whether a newcomer can find the page that answers a real task (#1431)
- **readme**: the README's examples match today's CLI: `otto monitor --live`, the current lab.json shape, and a coverage report built from a run
- **config**: every configuration page opens with a lead line saying what it is for and where to go instead (#1429)
- **setup**: every setup page opens with a lead line saying what it is for and where to go instead (#1429)


### Fixed

- **BREAKING** **host**: --user and --sudo on a docker container pick the docker exec user, and app shells open as their user (#1788, #1793)
- **docker**: building a namespaced image (library/ubuntu, registry:5000/team/app) no longer fails on a missing temp folder (#1789)
- **host**: a host with no timeout command still gets its time bounds, from a POSIX shell fallback (#1765)
- **host**: host probe reports base64_flag absent unless a decode really prints the decoded text (#1764)
- **host**: root never recurses into, or lands, anything another account holds
- **host**: put/get --user act with that user's permissions, and root logs in when it can
- **host**: key the transfer's forced elevation by the host itself, not its id
- **BREAKING** **host**: put/get --user root elevate through the login instead of logging in as root
- **docs**: keep the lab's architecture and network out of the docs captures
- **lab**: pin the Zephyr guests to the releases the tests expect, and let an x86_64 lab run the arm64 container fixture
- **link**: an impairment cancels its interface's timer whichever link launched it
- **project**: cleanup reports a clear it declined on a link with one named end
- **host**: a root login reboots and powers off without sudo or su
- **host**: an expects pattern that matches inside otto's marker lines no longer stops the command from being read
- **ssh**: follow asyncssh 2.24.2's defaults and its new nettle lookup
- **host**: a put onto an unmounted Zephyr filesystem no longer makes the device log an error
- **host**: cryptography 51's DSA deprecation from asyncssh's import no longer prints
- **host**: output read over telnet no longer starts with the NUL a telnet server sends after its own negotiation
- **test**: otto test shows otto's log once, as an instruction does
- **ci**: owner-approval posts its status from a workflow_run, since GitHub now blocks pull_request_target by default
- **host**: closing a local terminal session lets the shell's EXIT handler finish
- **install**: an air-gapped project's `requires-python` names the Pythons Step 1 staged, and nightly runs the page's project flow (#1588)
- **BREAKING** **host**: on the local host, a named session and an app shell run on a terminal
- **host**: a named session's `run()` refuses a command line too long to type, as the host's `run()` does
- **log**: a host verb that cannot reach its host keeps the failure's traceback in both log files
- **host**: cmd() on an AppShell whose app has exited raises AppShellExitedError at once
- **host**: an AppShell launch whose command fails raises AppShellLaunchError at once
- **docker**: cleanup and re-staging survive files a container left that the login cannot delete
- **init**: the scaffold says a declared [[products]] or [[dev_tools]] entry needs the [project] table


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix
- **github**: the bug report template sets the Bug issue type, not the deleted bug label


## [0.21.0] - 2026-12-03

### Added

- **BREAKING** **docker**: a fact reference reads the lab's own host and element fields: `${otto:host.<id>.<path>}`, `${otto:element.<id>.<path>}`, `${otto:parent.<path>}`
- **host**: a compose stack can be a product: `kind = "docker_compose"` builds and brings it up on install and takes it down on cleanup
- **docker**: `context_files` on [[docker.images]] places files from elsewhere in the project into a build context
- **BREAKING** **host**: every product and dev-tool kind is a class a `class =` entry subclasses, and DeclaredProduct is removed
- **lab**: declare a lab source once in ~/.otto/settings.toml and use it from any project by name (#1495)
- **init**: a new project and every quickstart show the four kinds of options class together
- **options**: otto host commands take the flags of the options classes that cover them, and otto.EVERY_VERB names every command
- **completion**: TAB offers a project's option flags only when the project takes part
- **host**: all_hosts, do_for_all_hosts and run_on_all_hosts take a filter function beside the id pattern (#1368)
- **BREAKING** **cli**: help and completion offer only what the run's projects contribute
- **BREAKING** **host**: project scope bounds every host surface
- **BREAKING** **options**: otto run and otto test offer a project's registered flags only when the project takes part
- **BREAKING** **options**: a class names the commands that offer its flags, and every command that uses the lab accepts them
- **BREAKING** **host**: exec() runs under a terminal by default where the host offers one, as run() does (#1261)
- **BREAKING** **project**: tests and listings search only the projects that take part (#1335)
- **host**: the probe opens one netcat listener for a moment on a Unix host that has netcat, to measure the listener checks (#1299)
- **BREAKING** **host**: an exec takes its session by one rule per host, and the exec routes and CommandResult.route are removed (#1261)
- **BREAKING** **options**: option values reach every body, hook and helper, and any options class can be read anywhere
- **BREAKING** **host**: exec runs on a shell session on every host family (#1261)
- **lab**: match tables accept a host's fixed facts, and tests keep the keys in step with the host model (#1312)
- **budget**: every TAB completion path is gated in file operations, by cost profile (#1257)
- **host**: otto host probe measures the netcat strategies and prints the nc_options to paste (#1300)
- **BREAKING** **host**: run(), exec() and open_session() take terminal=, and otto host exec takes --terminal/--no-terminal
- **templating**: the testbed and examples are templated, and a NetBox + Jsonnet lab is tested end to end (#1176)
- **host**: an ssh shell session can be opened without a terminal
- **BREAKING** **templating**: Jsonnet lab sources and inventories, otto.libsonnet, scopes, inspection and completion (#1176)
- **BREAKING** **inventory,link**: lab files share one reader and one document core, and declared links resolve once after composition, across sources (#1176)
- **BREAKING** **docker**: a container is a leaf; a container can never be another's parent
- **inventory**: named inventories, discovery and lab availability contracts (#1176)
- **env**: `otto env sync --otto <version>` and `create --otto` install the named otto release (#1015)
- **init**: the next steps and the lab README say to probe once the lab names real hosts
- **inventory**: NetBox virtual machines, opt-in (#1176)
- **docs**: release-notes pages built from the commit history, and every breaking mark carries its remediation (#1178)
- **BREAKING** **host**: a Zephyr command's output is logged line by line as it arrives (#935)
- **budget**: --update regenerates every interpreter's ceilings, each measured in a venv one builder makes (#1147)
- **cov**: the source view lets the reader choose its columns, and narrow windows show line, total hits and source (#888)
- **BREAKING** **host**: a command's result means the same on every route, and conformance contracts prove it per entry (#935)
- **BREAKING** **monitor**: every historical .json source is editable, one source per URL (#958)
- **release**: the release trusts main's CI verdict and runs only what it alone can prove (#1008, #948)
- **gate**: the matrices are verified on every landing and certified only at the release (#849)
- **budget**: approvals in a committed file, judged over every minor, cached by measured tree, attributed per path (#1008)


### Changed

- **options**: which registrations a selection keeps is the scope rule's walk admission
- **options**: otto run and otto test offer registered flags through the one implementation every command uses
- **host**: one function says whether a command gave no exit status (#1306)
- **transfer**: the netcat ladders are declared in one table, and every strategy runs on every bed host that has its tool (#1300)
- **params**: options are validated only by build_options; the pre-0.29 secret-default workaround goes (#1119)
- **cli**: the root group reaches Typer's internals through the adapter too (#1118)
- **gate**: a classification parses each source text once
- **web**: the two endless loops are spelled `while (true)`
- **cli**: Typer's private internals are reached in one module, and a lint rule refuses them anywhere else (#1118)
- **host**: asyncssh loads without running a compiler to look for liboqs (#659)
- **host**: every reboot verdict message comes from one frame (#451)


### Dependencies

- **deps-dev**: ty 0.0.102, with the rules it renamed spelled by their new names
- **deps**: bump the routine group across 1 directory with 16 updates
- **deps-dev**: bump @biomejs/biome from 2.6.4 to 2.6.7 in /web
- **deps-dev**: bump the vitest group across 1 directory with 2 updates
- **deps**: bump pytest-asyncio from 1.4.0 to 1.5.0
- **deps**: bump the react group across 1 directory with 2 updates
- **deps**: bump the react-aria group across 1 directory with 2 updates
- **deps-dev**: bump types-requests
- **deps-dev**: bump knip from 6.43.0 to 6.45.1 in /web
- **deps**: bump opentelemetry-api from 1.45.1 to 1.45.2
- **deps**: bump the routine group across 1 directory with 7 updates
- **deps-dev**: bump ruff from 0.17.3 to 0.17.5
- **deps**: otto runs on typer 0.29, reading parameter types through typer's own API (#1090)
- **deps**: bump the tailwindcss group across 1 directory with 2 updates


### Documentation

- **specs**: fact references name the lab's own host and element fields (#1529)
- **docker**: the built-image how-to offers its example as a download and shows how a fact reference reads the lab file
- **specs**: repo files in a Docker build context, and a compose stack as a product (#1522, #1523)
- **specs**: one concrete, subclassable class per product kind and dev-tool kind (#1519)
- **options**: every guide, example and the init scaffold read options with ctx.options where a ctx is in hand, and register for every command with otto.EVERY_VERB
- **specs**: ctx.options and otto.get_options match: one lookup, the same signature (#1331)
- **host**: the session transport docstring links the hooks section where its contract now lives (#1428)
- **specs**: user-level lab sources, so one lab repository serves every project (#1495)
- **specs**: host commands use the shared dry-run seam, and the scaffold's four live classes supersede §8's commented lines (#1331)
- **extend**: Custom host classes is a how-to, and the commands otto runs as its own move to the exec reference (#1428)
- **extend**: Sessions is a how-to, and the exec frame, closing a session and the session transport hooks move to a reference page of their own (#1428)
- **extend**: Extending the CLI is a how-to, and the rules for registered commands move to a reference page of their own (#1428)
- **extend**: using the reservation library in your own tool gets a how-to page, and Reservation backends is reference (#1428)
- **options**: a required project that takes no part on its own offers no registered option flags (#1480)
- **extend**: CLI-exposed verbs is reference, and registering product and dev-tool providers moves to the providers how-to (#1428)
- installation is a how-to with its dependencies on a reference page, and the pages outside the four areas name their type (#1428)
- **extend**: Extend otto groups its pages as how-to guides and reference, and every single-type page names its type (#1428)
- **cli**: Editor setup is a how-to and Use-cases a reference, so every command page names its type (#1428)
- **cov**: embedded coverage is a how-to, and its pipeline, configuration and board limits move to a reference page of their own (#1428)
- **cov**: kernel-module coverage is a how-to, and otto_kmodcov's rules move to a reference page of their own (#1428)
- **cov**: reporting three tiers and coverage from a long-running process get how-to pages of their own (#1428)
- **cli**: a first docker deploy gets a how-to page, and the docker, env, cache and schema pages link what they restated (#1428)
- **cli**: Default lab actions links the override rules and the project scope instead of restating them (#1428)
- **cli**: taking a lab down and creating the dashboard's TLS certificates get how-to pages of their own (#1428)
- **configuration**: Templated labs is a how-to, and its rules move to a reference page of their own (#1428)
- **cli**: every single-type command page names its Diátaxis type (#1428)
- **configuration**: adopting an inventory gets a how-to page of its own, and Host inventory keeps only the reference (#1428)
- **specs**: otto lab render prints a lab's secrets redacted instead of refusing the document (#1269)
- **spec**: -l TAB offers every lab while a project takes part under any lab
- **configuration**: every configuration page is one Diátaxis type, and the team checklist and CI host keys get how-to pages of their own (#1428)
- **setup**: Writing tests is a how-to, and what otto adds to pytest moves to a reference page of its own (#1428)
- **setup**: every setup page is one Diátaxis type, and Writing instructions' reference rules move to a page of their own (#1428)
- a glossary defines otto's core terms, and the setup pages link each one on first use (#1427)
- the "I want to…" page links the table that says whether an install change goes on the product or in the action
- an "I want to…" page lists common goals, each linked to the section that answers it (#1426)
- **setup**: one table says whether a per-host install change goes on the product or in the project's install action (#1424)
- **specs**: otto's own commands are parsed with the user's aliases cleared, in the shell already open (#1405)
- **console**: a console whose shell outlives the session and has no alias (BusyBox hush) is recorded as unsupported (#1406)
- **setup**: the examples' own install flag is --channel, so it no longer reads as otto's --field/--debug variant (#1423)
- **search**: the site search is Pagefind, so a search opens the section that answers it (#1425)
- **specs**: the owner's rulings on which commands accept registered options, and the review findings on stages 2 and 3 are folded in (#1331)
- **host**: a command run under a terminal sends its colour codes into the output (#1398)
- **specs**: a console shell that outlives otto's session keeps its own settings (#1358)
- **specs**: exec-as-run stage 4 is one pull request, and otto's own commands keep their mode through one private entry
- **specs**: the netcat design drops the probe's line about a capped listener it could not confirm ended
- **specs**: configuration-first scope, every surface sees only the active projects
- **specs**: the guards design's ruling on the probe's listener is superseded by the netcat design
- **specs**: an entry means every command, a command declares that it accepts options, and a project out of scope offers no flags (#1331)
- **specs**: option values reach every body, hook and helper (#1331)
- **specs**: a link to a host whose record was skipped says why (#1305)
- **specs**: every netcat implementation and strategy is verified on the bed and documented (#1315)
- **specs**: exec() is a short-lived run() on every host family
- **specs**: the import-budget project gets its own lab, and a fixture the base cannot run stops the delta (#1289)
- **specs**: match tables accept a host's fixed facts, guarded against drift from the host model (#1312)
- **specs**: every TAB completion surface is measured in file ops by cost profile (#1257)
- **spec**: the netcat probe may ask about the session's own port, offers no pin under --user, and measures last
- **spec**: the pinned-rung error keeps ValueError, the connect wait is named by route, and the marker helpers stay put
- **spec**: a written list wins over a default pin, and the netcat ladders and parsed command output get guards (#1295, #1296, #1297)
- **host**: the login proxy docstrings give the prompt watch its real cost (#1279)
- **spec**: completion never hides a host --lab loads (#1185)
- **specs**: std.trace output stays visible on stderr, and the Jsonnet binding per platform (#1176)
- **cleanup**: say what cleanup leaves on a host and why (#838)
- **spec**: cleanup owns the traces otto placed (#836, #837, #838)
- **docker**: a timed-out or cancelled container exec leaves its command running
- **specs**: the container cells are paused, and the identity redesign is in the backlog
- **kmod**: a kernel-module product is separate from its coverage, and otto_kmodcov is optional
- **specs**: templating examples, testbed configs and walkthroughs are phase-3 deliverables (#1176)
- **specs**: lab templating after review: D6, remote-only Ansible and Terraform, scope rulings (#1176)
- **specs**: lab templating over externally owned inventories (#1176)
- **specs**: container cells for the command contracts, and container identity as its own design
- **setup**: probe and pin every Unix host, BusyBox included, after its first command
- **specs**: host probe is the setup step nobody can miss
- **specs**: one answer to which docs files are hand-written source
- **setup**: selecting hosts with all_hosts() is taught where instructions and tests are
- **specs**: all_hosts() visible where instructions and tests are taught
- **specs**: release-notes pages built from the commit history
- **agents**: drop the "do not worry about backwards compatibility" rule
- **specs**: the coverage report's source view lets the reader choose its columns (#888)
- **contracts**: "Command contracts" overview with one generated page per command (#1096)
- **specs**: behaviour promises conformed on every route, command execution first (#935)
- **todo**: periodic review 2026-11-12 — breakage by kind, weak areas, practice, focus
- **host**: connection-manager doubles build through the real constructor, as the documented example now does (#1023)
- **env**: the virtual-project decision links the installation page instead of naming its source path (#554)
- **cov**: the reset's directory-removal link carries its own title (#722)
- when main goes red, revert the landing only if its diff holds the failure (#1045)
- **specs**: every historical .json source is editable, one source per URL (#958)
- **lifecycle**: name the private prompt handoff as a literal, not a cross-reference (#1026)
- **specs**: release deduplication, matrix verify/certify split and the CI budget gate (#1008)


### Fixed

- **host**: a staging directory the lab cannot give is refused in one error line, not a crash (#1280)
- **monitor**: a monitor with no built dashboard says to run `make web` in one error line (#1439)
- **host**: host probe tells you to pin into the host's entry in its lab file or template (#1271)
- **lab**: a templated lab's failed input inventory is named as the user declared it (#1268)
- **lifecycle**: after a forced interrupt, host closes return at once instead of holding up the exit
- **docker**: a container command without a terminal returns its output and errors in the order they were written (#1327)
- **monitor**: an interrupted monitor closes its archive even when a host close outlives the teardown deadline
- **lab**: otto lab render prints a lab that holds passwords, with each one redacted (#1269)
- **host**: an incomplete or invalid command on a pipe gets the shell's verdict at once
- **BREAKING** **console**: a console whose shell is restricted is refused where otto would start a work shell, which ran unrestricted (#1432)
- **host**: a timed-out or cancelled ssh exec gets TERM and a bounded grace before it is killed (#1326)
- **host**: a TAB in a typed command reaches a shell with no line editor as one byte on a terminal without iexten (#1321)
- **BREAKING** **host**: otto's own commands are parsed with the user's aliases cleared
- **budget**: a surface whose buckets moved at an unchanged total no longer stops the delta when every rise is approved
- **completion**: a warm TAB reaches a plugin's nested group that holds one command
- **BREAKING** **host**: on a console whose shell outlives the session, otto works in a child shell and leaves the shell it found as it was (#1358)
- **host**: a telnet console that serves one client and refuses a connection is not dialled a second time (#1375)
- **cli**: a second Ctrl-C just after cleanup finishes exits 130, not with a traceback and exit 1 (#1376)
- **host**: a telnet session whose first login the device refuses is opened once more, and the failure quotes what the device sent (#1359)
- **config**: a settings file, lab file or link that fails validation is refused on one line, without the rejected values (#1353)
- **host**: the probe no longer reports a netcat listener it could not confirm ended when the lifetime cap ends it (#1351)
- **host**: a TAB in a command typed before the shell is back at its prompt arrives as a TAB on bash, zsh and mksh (#1356)
- **host**: a typed command is read as a script line: `!word` is literal and `#` starts a comment on bash and zsh (#1346)
- **host**: stopping a command on a session without a terminal starts one grep a sweep, not one for each process (#1354)
- **inventory**: a refused value is described by its keys or its type, never by what it holds (#1332)
- **lab**: a link to a host whose record was skipped says the record was skipped, and why (#1305)
- **transfer**: a netcat that ends before the transfer starts is reported at once with its exit status (#1317)
- **budget**: the import-budget project reads a lab of its own, and a project the base cannot run stops the delta (#1289)
- **transfer**: a netcat that listens on IPv4 and IPv6 is counted as one listener (#1304)
- **transfer**: a netcat listener check that cannot answer stops at once, and each wait names its stage (#1297)
- **transfer**: a netcat port scan reads only the port, and a strategy that failed is named (#1296)
- **host**: a list the user writes selects its first entry over a default pin (#1295)
- **BREAKING** **cov**: a host's and a coverage tier's lcov_args follow one rule, with one message
- **doctor**: otto init agrees with dispatch on the default inventory in an active project (#1186)
- **doctor**: a stale overrides entry of a jsonnet lab source is warned of (#1238)
- **doctor**: an inventory a jsonnet lab source reads is not warned of as unused (#1239)
- **host**: a declared stage_dir equal to the login home another entry falls back to is refused once the home is known (#1251)
- **host**: a connection reset during a command is the lost-connection outcome on every transport (#1085)
- **deps**: every runtime dependency has an upper bound (#1287)
- **completion**: a host is offered under every lab --lab loads it in (#1185)
- **host**: a generic parse spec no longer crashes the app shell on Python 3.10, and one predicate decides a class check on an annotation (#1249)
- **BREAKING** **host**: cleanup removes the files otto staged, and a declared stage directory left empty (#837)
- **BREAKING** **host**: uninstall of a docker image product removes only the container (#836)
- **BREAKING** **cli**: otto docker and otto cov get/clean run the reservation gate (#1057)
- **BREAKING** **host**: an ftp transfer behaves the same with and without a progress bar (#1062)
- **BREAKING** **host**: a host's shell is declared once, as command_frame; userland_options.shell_dialect is removed (#1222)
- **BREAKING** **host**: a TAB in a typed command arrives as a TAB; other control characters are refused (#1224)
- **host**: reboot --wait counts a probe as down only when it never reached the host
- **host**: a console put no longer starts with a remove that fails on the device (#972)
- **BREAKING** **test**: a repeated run's threshold decides its exit code, and an unstable run exits 3 (#1058)
- **BREAKING** **host**: a partly installed host is neither installed nor uninstalled (#1056)
- **cli**: a failed file transfer prints each file's error once (#1219)
- **BREAKING** **host**: a numeric host option refuses a boolean or a string at every entry point (#1001)
- **bed-lease**: a bed target whose step fails still releases its lease (#1011)
- **host**: a command that times out says so on the command line (#1098)
- **host**: a transport failure during a shell put is no longer reported as an unreadable local file (#1141)
- **host**: a pasted probe pin changes a menu only on evidence and keeps its order (#450)
- **BREAKING** **deps**: raise the dependency floors otto does not work below, and test otto at its floors per push and nightly (#1181)
- **bed-reap**: the reap kills an interrupted run's otto-check echoes, and the bed oracle sees them (#1131)
- **bed-reap**: every reap brings a console left logged in back to its login prompt, or refuses the lane naming it (#1124)
- **BREAKING** **docker**: a container's exec logs on the container, live (#1199)
- **lint**: every docs checker skips the same non-source files, rendered pages included
- **tests**: the no-recordings fixture replaces the cached vocabulary readers instead of clearing them
- **BREAKING** **host**: expects=, sudo= and user= have one effect on every host, or are refused by name (#935)
- **budget**: an approval holds on both machines, so a release cut from the aarch64 dev VM passes its budget stage (#1161)
- **BREAKING** **host-cli**: comma-list and key=value elements are validated by pydantic at parse time (#1120)
- **BREAKING** **host**: the host log receives the lines of a command's value, and one standing log mode governs run, send, expect and a dry run (#935)
- **budget**: measure otto's surfaces in a runtime-only venv, so dev-only pytest plugins stop counting (#1150)
- **monitor**: the dashboard withholds Import from its first paint, not from the boot's start (#1148)
- **web**: pin react-aria 3.52.1 until upstream fixes overlays stuck exiting (#1151)
- **BREAKING** **host**: exec as another user runs on that user's own pooled session, set up as them (#935)
- **BREAKING** **host**: one line turn for a single-line host, taken across the user switch; a hook's host-level re-entry is refused by name (#935)
- **BREAKING** **host**: a cancelled shell command is stopped before the cancel returns (#935)
- **tunnel**: a tunnel process still exiting after its kill is not a survivor (#1135)
- **monitor**: an event id or a source count on the wire is an integer, nothing else (#1035)
- **BREAKING** **host**: a shell-routed exec runs in a frame of its own, with its state, stdin, terminal and stop defined (#935)
- **monitor**: a refused switch stops waiting once a newer import starts (#1040)
- **monitor**: a snapshot that loses a replayed fragment is never seen acknowledged (#1037)
- **monitor**: the unreadable-format warning is worded for review tabs too (#1038)
- **monitor**: a dashboard tab hidden for 30 s lets its stream go, and catches up when shown (#1041)
- **monitor**: a server that refuses the first stream is still a server, not a static shell (#1042)
- **monitor**: the events panel keeps keyboard focus after a delete, so Escape closes it (#1032)
- **BREAKING** **host**: one exit status, one timed-out value and one bounded stop for commands on the process routes (#935)
- **host**: a console reboot's logout words what the reset found (#451)
- **host**: a console reboot that never took logs the line out (#451)
- **host**: the reboot probe's error import stays off every command's startup path (#451)
- **host**: a console reboot that never took says so instead of timing out (#451)
- **BREAKING** **host**: a rebuild releases the dropped connection manager's hops (#1023)
- **scripts**: the docker cleanup capture is unordered, and a refresh keeps an artifact whose lines only moved (#1046)
- **BREAKING** **env**: a project with no build backend is installed by its dependencies, never built (#554)
- **cov**: the fetch reads "no cov_dir" through the reset's own guard (#722)
- **cov**: the reset's check answers a removed cov_dir without running find (#722)
- **cov**: a clean that empties the coverage directory removes it too (#722)
- **cov**: the counter reset removes the directories it emptied, below cov_dir (#722)
- **lifecycle**: a forced exit ends the process while the prompt's thread is inside a write (#1048)
- **scripts**: lab_health dials each credential-less console once (#449)
- **monitor**: root the review-source refusals at OttoError (#958)
- **lifecycle**: an interrupted prompt finishes writing, then never writes again (#1026)
- **cli**: Ctrl+C at an interactive prompt ends the command there (#1003)
- **monitor**: a review edit refused as changed shows the saved event, with a neutral message (#992)
- **BREAKING** **monitor**: the event editor sends only the fields you changed, so a stale tab no longer writes them back (#993)
- **BREAKING** **monitor**: library and archive event writes refuse a backward span, as every HTTP write does (#994)


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix, where typed input on the BusyBox console now passes (#1321)
- **matrix**: re-measure the bed support matrix with exec() under a terminal by default
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **lab**: the test login needs its password for sudo on test1 and test3 (#935)
- **matrix**: the support matrix carries exec-signal-exit as measured on the bed (#935)
- **matrix**: the support matrix carries the entry on every command cell and the exact-output surface (#935)


## [0.20.0] - 2026-11-11

### Added

- **BREAKING** **host**: reboot --wait's bounds are a per-host reboot_options table, layered like the others (#979)
- **BREAKING** **lab**: the Ubuntu 24.04 chaos reboot guest on test4, provisioned, declared and reachable (#985)
- **api**: the teaching check judges every taught call's shape, in code blocks and in prose spans
- **BREAKING** **api**: the hooks a subclass must supply are declared obligations, not NotImplementedError by convention
- **BREAKING** **api**: per-symbol manifest entries, withdrawn-right tokens, the keyword lint and the rights judge
- **web,docs**: the otter mark for otto monitor and a hero on the docs index
- **BREAKING** **monitor**: undo and redo for dashboard events
- **monitor**: pick any event colour from a wheel or an exact hex


### Changed

- **models**: the event-style registry lives in models/monitor.py, not a leaf of its own
- **models**: the version pattern lives in models/base.py, not a leaf of its own
- **BREAKING** **api**: the public interfaces are keyword-only after their positional subjects; the CLI follows the signature
- **BREAKING** **api**: plumbing classes nothing reaches leave the public surface
- **BREAKING** **api**: the rights sweep — withdrawn constructors and obligations, the positional exception list, @final


### Dependencies

- **deps**: bump cffi 2.1.1 and pydantic 2.14.3 for cp315 wheels


### Documentation

- **specs**: chaos reboot guest design (#985, #979, #435)
- **specs**: keyword-only public interfaces, and what a class lets a user do
- **specs**: event undo and redo in the monitor dashboard (#929)


### Fixed

- **BREAKING** **host**: reboot's down phase probes through a throwaway connection, never the cache (#435)
- **covapp**: state colours tint the flag pills and the stale row, never their text (#919)
- **monitor**: review-mode event writes resolve and write under one lock, like live mode (#941)
- **monitor**: a naive event timestamp means UTC, so a mixed write is no longer a 500 (#965)
- **monitor**: every library and archive event write refuses a blank label, like the HTTP writes (#964)
- **BREAKING** **cov**: capture.json no longer carries the unused display_name (#944)
- **models**: a colour, max-age or version with a trailing newline is refused (#931)
- **api**: the alias check compares implementer, and a class's members with it
- **docs**: draw the supported-Python badge locally so the offline docs show it
- **monitor**: overlays open with focus in their first field, so a nested popover restores focus (#957)
- **gate**: workflow files route to the guards that pin them, not the full gate (#952)
- **host**: the handshake reaches READY under set -e without stty or printf (#953)
- **host**: no tail of a probe line can open a quote, a brace or feed zsh's cat (#853)
- **monitor**: a late event result acts only in the editor or mark popover that sent it
- **monitor**: event colour swatches are named, keyboard-friendly and show custom colours
- **BREAKING** **monitor**: one registry decides event colours and dashes; colours must be hex
- **test**: abort a hung group's children before their parents


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix
- **gate**: the chaos lanes are gate lanes again (#985)
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support and kmodcov matrices
- **BREAKING** **gate**: the chaos lanes are suspended as gate lanes until the bed survives a warm reboot


## [0.19.0] - 2026-11-07

### Added

- **BREAKING** **cov**: otto computes GCOV_PREFIX_STRIP from the product's build root (#788)
- **init**: --inline-hosts writes one lab file with its hosts inline (#787)
- **gate**: carry a bed stamp across a rebase when the landing replays and main's delta has no bed lane
- **BREAKING** **env**: otto depends on uv, and otto env runs the uv installed with otto (#555 step 0)
- **gate**: landing enforcement — the slim local gate, the local-gate status, main closed to direct pushes, the release through a pull request
- **scripts**: a src-leaf tip runs the bed half and its scoped quick, not make coverage
- **make**: a coverage-bed lane, the bed half of the coverage selection
- **scripts**: the full gate's static lanes include the TypeScript checks
- **scripts**: land through a pull request; drop the local hostless tip lane
- **scripts**: reap the bed at every lane's start and green exit, and by hand
- **scripts**: lease the bed per lane, readable by otto reservation
- **scripts**: run the full gate's static lanes before its test suites
- **scripts**: record what every gate lane costs, and print it


### Changed

- **cli**: render --dry-run plans in one place for link and tunnel
- type-check clean under ty 0.0.95's typeshed and override rules, ahead of the bump


### Dependencies

- **deps-dev**: bump greenlet from 3.5.3 to 3.5.6 for Python 3.15
- **deps-dev**: bump @biomejs/biome from 2.5.14 to 2.6.4 in /web
- **deps-dev**: bump knip from 6.38.0 to 6.43.0 in /web
- **deps-dev**: bump the flagged transitive web packages
- **deps**: bump the Python lock for the open Dependabot security alerts
- **deps-dev**: bump jsdom from 30.1.1 to 30.1.3 in /web
- **deps-dev**: bump @vitejs/plugin-react from 6.1.1 to 6.1.2 in /web
- **deps-dev**: bump vite from 8.3.0 to 8.3.5 in /web
- **deps-dev**: bump ruff from 0.16.9 to 0.17.3
- **deps**: bump wouter from 3.12.0 to 3.13.0 in /web
- **deps-dev**: bump ty from 0.0.84 to 0.0.95
- **deps-dev**: bump hypothesis from 6.168.3 to 6.168.5
- **deps**: bump astral-sh/setup-uv from 10.2.0 to 10.3.3
- **deps**: bump pyasn1 from 0.6.4 to 0.6.5
- **deps-dev**: bump undici from 8.10.2 to 8.12.3 in /web
- **deps**: bump fastapi from 0.141.1 to 0.156.8
- **deps-dev**: update uv-build requirement from <0.13.0 to <0.14.0
- **deps-dev**: bump @types/node from 26.6.3 to 26.6.4 in /web
- **deps**: bump shiki from 4.4.3 to 4.5.0 in /web
- **deps-dev**: bump monocart-coverage-reports in /web
- **deps-dev**: Bump the vitest group across 1 directory with 2 updates
- **deps-dev**: bump types-requests
- **deps**: bump actions/setup-node from 7.0.0 to 7.1.0
- **deps**: bump sse-starlette from 3.4.11 to 3.5.0
- **deps**: bump pysnmp from 7.1.29 to 7.1.30
- **deps**: bump uvicorn from 0.52.4 to 0.54.0
- **deps**: bump starlette from 1.6.0 to 1.7.0


### Documentation

- **specs**: landing enforcement — BED_REACH no longer holds for every script
- **spec**: coverage and docker bed batch design (#778, #783, #782, #777)
- **spec**: non-tty output width design (#785)
- **spec**: every release of a single-client console drains it to quiet first (#386)
- **contributing**: landing a batch, the ordering rule, the review tiers
- **specs**: landing throughput — rebase-tolerant bed stamps, one hostless session per tier, bookend certificates, the batch text
- **contributing**: the author gates and opens the PR; only the maintainer pushes to main
- **contributing**: a gate may be stopped whenever its result is moot
- **specs**: coverage-bed tip, what the census and the reviews corrected (#797)
- **specs**: coverage-bed tip design (#797)
- **specs**: bed lease and bed reap design (#794, #759)


### Fixed

- **monitor**: deleting an event asks in a dialog that names it
- **monitor**: Stop and End span disable as soon as the tracked span ends anywhere
- **monitor**: event actions ignore repeat presses while a request is pending
- **monitor**: a new event shows at once in the live window, without waiting for the next metric
- **monitor**: crowded event labels keep the earliest events, and "(+N)" lists the hidden ones
- **BREAKING** **cov**: name the hosts and sources a run used; label runs <host>/<product> (#790)
- **gate**: lanes run without the gate's lease budget (#821)
- **BREAKING** **suite**: --cov-dir names the run dir that otto cov report reads
- **cov**: the report header and the runs table hold their layout from 820 px up
- **cov**: tier chips keep their colour off the text; one function decides tier default colours
- **monitor**: event labels never overprint or leave the plot
- **monitor**: the event editor refuses incomplete dates and says why
- **BREAKING** **monitor**: importing a file while live makes the file the only data source
- **BREAKING** **host**: install passes over products that are already installed
- **BREAKING** **session**: a login that cuts the first shell line short no longer leaves output with \r\n
- **BREAKING** **layout**: one default xdir and one run shape for the CLI and library calls
- **monitor**: one SIGINT with a dashboard stream open drains instead of forcing
- **cli**: print user text in status lines literally, emoji included
- **init**: suggest template test names only when the template tests exist
- **cli**: error and help text points at the answer
- **cli**: hint that global options go before the subcommand
- **BREAKING** **cov**: coverage data belongs to cleanup, never to uninstall
- **cov**: reset counters with POSIX find -exec and prove none remain
- **cov**: cov report reads a stopped docker_image product's objects (#782)
- **docker**: install over a stopped container of the same name (#783)
- **BREAKING** **cov**: declare a unit build directory once, under the product it tests (#778)
- **cli**: render whole lines and literal ids when no terminal is attached (#785)
- **completion**: serve a host enumeration that missed its deadline for 5 minutes, not a day (#744)
- **BREAKING** **cli**: predicate verbs exit 1 when they answer False (#781)
- **snmp**: survive cancelling snmp_get under pysnmp 7.1.30 (#742)
- **BREAKING** **telnet**: drain a single-client console to quiet before every release (#386)
- **test**: a pytest session a test starts takes a temp root of its own
- **web**: satisfy the style rules Biome 2.6 promotes to the default set
- **scripts**: let Biome's run summary through the web warnings gate
- **web**: satisfy the checks biome 2.6 adds, ahead of the bump


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix


## [0.18.0] - 2026-11-01

### Added

- **completion**: live test names on TAB when the cache is off (#764)
- **cli**: otto cache enable / disable (#764)
- **cache**: off reaches the TAB shim and clears a workspace's completion files (#764)
- **config**: the cache switch covers otto test's tables (#764)
- **config**: [cache] enabled user setting and cache_enabled() (#764)
- **scripts**: docs captures take an env, always-run teardown and the docker host lease
- **BREAKING** **logger**: otto's output goes under one otto-output directory
- **cov**: `otto cov check-stamp` and `otto cov embedded-gcov finish` share one gcov stamp guard
- **init**: `otto init --embedded-gcov` writes the patch, a starter and a commented settings block
- **cov**: ship the embedded-gcov patch and a starter; `otto cov embedded-gcov export/check`
- **host**: OTTO_INIT_TIMEOUT sets the readiness deadline for every host without its own
- **quality**: lint-arch ratchets duplicated code against a committed baseline (#738)
- **docker**: otto docker image ls, rm and prune
- **BREAKING** **cov**: the unit tier reports only product sources
- **BREAKING** **cov**: pair coverage by path, capture every product, report failures once
- **run**: otto run uninstall-tools removes dev tools


### Changed

- **scripts**: one module decides what a child's process group holds and whether it is gone
- **cache**: off bypasses the cache and deletes nothing (#764)
- one core runs a host command elevated unless root
- one check decides whether a session acts as root
- **host**: `_can_elevate` alone decides whether a session can elevate
- **docker**: one source for the declared use-case names
- **host**: the run policy, kmod residency and the command list each get one home (#740)
- **docker**: every docker compose command comes from one builder
- ten restated decisions get one home each, the small folds of #740 (#740)
- **host**: one session policy and one tree-transfer arm on the base host (#740)
- **BREAKING** **context**: the per-call host overrides are one table every fleet entry forwards (#740)


### Dependencies

- **deps**: bump certifi, anyio and GitPython past their critical advisories
- **deps**: bump asyncssh from 2.24.0 to 2.24.1


### Documentation

- **cov**: one home each for the clean order, the flush rule and the cov_dir lifecycle
- **docker,monitor**: build the image onto its host; headless monitoring; which dashboard URL
- **cov**: one place per unit build dir; containers, reports and kernel-module counts
- **use**: the joining page answers first; host get and the predicate verbs say what they do
- **run**: uninstall leaves cov_dir alone; --ensure, teardown and cleanup say what they reach
- examples read a command's exact value
- **spec**: exact command output in tests (#712)
- **cov**: what clang branch records mean and the lcov they need (#731)
- name both causes of a wrapped capture record's drift, and record the follow-up
- **spec**: fingerprints share the stat classes; schema 29; stat()'s fold (#764)
- **spec**: one stat classification; live names skip only the failed project (#764)
- **spec**: off bypasses without deleting; live test names (#764)
- **spec**: drop the stale environment source (#764)
- correct the cache-off costs and consequences (#764)
- turning otto's cache off (#764)
- **spec**: turning otto's cache off (#764)
- the docker track (#594 L4.5)
- **examples**: the docker track's example and its hostless checks
- **docker**: the docker page opens with a first deploy
- **contributing**: only a landing's tip is gated
- **spec**: the security cluster before 0.18.0
- **agents**: one decision, one place
- the embedded track (#594 L4.3)
- **todo**: the duplication sweep backlog (#738)
- **setup**: the kernel-module track (#594 L4.2)
- the citation lint (#594 L5)
- the shell track (#594 L4.1)
- **install**: set up an otto project's pyproject.toml with uv
- lab configuration by area, coverage rules stated once, extension gaps closed (#594)
- **spec**: the unit tier's toolchain setting and the container scan
- **spec**: coverage pairing, accumulation and the unit-tier filter
- **kmodcov**: name the reader tests' compilers as a dev prerequisite
- entry paths — chooser, one Installation, first lab, Joining (#594)
- **BREAKING** pages grouped by reader (#594)
- **spec**: #594 — the docs reorganized by reader, with checked quickstart tracks


### Fixed

- **scripts**: budget-delta lets one operation change bucket between runs
- **scripts**: budget-delta measures a base that predates the command-list helper
- **test**: the parens-in-comm test sleeps in this interpreter, not in `sleep`
- **test**: the image prune test builds its dangling image untagged
- **test**: the embedded coverage e2e names the inner run's own failures
- **test**: a hung child session fails with every process's stack and leaves nothing running
- **BREAKING** **host**: local exec returns a command's exact output, one line rule shared with the ssh channel
- **scripts**: capture alignment counts terminal cells, and its test drives a real capture
- **scripts**: a docs capture's log source column does not move with a redacted value's width
- **cli**: every shell's completers print to nowhere
- **cli**: a completer that prints offers only its words
- **cli**: what an init module prints never reaches a completing shell
- **cache**: the inventory fingerprint shares the rebuild's stat; no schema literals (#764)
- **completion**: the live child's answer survives its scratch cleanup; docs (#764)
- **cache**: every fingerprint classifies stat errors as the shim does; schema bump (#764)
- **completion**: the live child's stdout stays closed to everything but its answer (#764)
- **completion**: live names skip only the project that failed (#764)
- **cache**: one stat classification for the shim and the digest (#764)
- **shim**: only a missing settings file is absent (#764)
- **cache**: final-review fixes — unreadable settings mean off, safe removal, honest disable (#764)
- **config**: drop a dead verb branch; empty-loc errors read cleanly (#764)
- **cli**: enable/disable decide from the validated setting; one-line errors (#764)
- **cache**: an unstat-able settings file is absent, as the shim sees it (#764)
- **cache**: the shim and the digest read one settings stat (#764)
- **cache**: the settings stat is the shim's alone; warm otto -h stays flat (#764)
- **params**: secret fields are found on every Python when an annotation cannot be resolved
- **host**: a run that turns command output off keeps it off the console
- **BREAKING** **host**: a transfer's quiet output silences only its own commands
- **BREAKING** **cov**: a product whose coverage could not be fetched is a failed product
- **host**: a host closed on one event loop gets fresh locks on the next
- **BREAKING** **docker**: cleanup removes what otto staged on the docker host
- **BREAKING** **docker**: a cached rebuild keeps its image ID
- **BREAKING** docker staging lives in a private per-account root (#550, #751)
- **BREAKING** host addresses are validated and hop commands quote every value (#547)
- **BREAKING** SSH host keys are checked by host ID: accept new, refuse changed (#552)
- **BREAKING** the elevation password goes only to a random sudo prompt, once; expect responses are never logged (#549, #551)
- **BREAKING** a failing expect() reports only the values its call reads (#548)
- **BREAKING** credentials are SecretStr and tracebacks hide password-holding frames (#487)
- **test**: the lane-leg gate collects testpaths once and carries its own budget
- **test**: the bed grouping hook schedules only integration items
- **BREAKING** **docker**: a use-case's up, down and rollback run under one staged env launcher (#748)
- **BREAKING** **docker**: the container-id lookup waits through the shared deadline poll
- **BREAKING** **docker**: `otto docker compose down` removes only what its deploy staged
- **BREAKING** **host**: a path under an unsearchable directory is unknown to a tree walk, not missing
- **BREAKING** **docker**: a failed start rolls back only what it started, on both paths
- **BREAKING** **docker**: the use-case deploy re-runs up once on docker's network race
- **BREAKING** **host,cov**: an options extra may not name a field, and one reader of lcov text (#740)
- **test**: the docker reaper waits for every live stack in its session
- **host**: a Unix shell gets 10 s to answer the readiness probe, and a host can set its own deadline
- **host**: telnet_options.connect_timeout bounds the telnet connect
- **check**: the sweep bound's docstring restates the shorter listener wait (#738)
- **quality**: a count-spelled poll is a hand-rolled deadline poll (#738)
- **BREAKING** **cov**: clang 21 coverage files are read by llvm-cov and resolve their sources
- **test**: the deleted-file refresh test holds on tmpfs (#719)
- **test**: the kernel-module init test runs otto with the session's bytecode prefix
- **logger**: an empty write goes straight to the stream, never through the queue
- **logger**: a logged line prints before the CLI output that follows it
- **test**: the shell-history control lets bash save before the session ends
- **test**: the JUnit banner is centred for the file it names
- **gate**: a lane re-run keeps every stamp that can still be true
- **cov**: a coverage refusal names the settings it checked and what is missing
- **BREAKING** **host**: the shell route returns a command's exact output: blank lines and carriage returns kept, telnet NULs gone
- **host**: exec over ssh no longer adds an empty last output line
- container-host follow-ups — comment-only and continued commands frame, stopped containers named, staging race gone
- **BREAKING** container hosts — owned containers join run verbs, backgrounded commands return, out-of-scope links are declined
- **docs**: API docstrings link to pages, and every docs path otto names exists
- otto's messages link to the published docs
- **init**: generated project files link to the published docs
- **cli**: --show-lab draws the lab as a tree instead of a Python repr
- **cli**: with no project found, listings and lab commands say so and exit 1
- **init**: --kmodcov appends the documented [[dev_tools]] stub
- **docker**: a missing Dockerfile or context is a one-line config error
- **products**: staging creates a missing stage_dir and failures say why
- **cli**: help text names the settings section it refers to
- **BREAKING** **log**: log records render Rich markup only when they ask for it
- **host**: device output and command echoes keep their bracketed text
- **cov**: a [coverage] hosts pattern naming only containers collects them
- **kmodcov**: the CI install guard checks clang too
- **kmodcov**: a failed dump also points at dmesg
- **kmodcov**: counts accumulate across module loads
- **run**: a dry-run cleanup previews every removal, host by host
- **host**: a missing literal debug-log path no longer fails the next cleanup
- **host**: a refused install still plans its uninstall
- **host**: cleanup of a docker image product whose container is already gone succeeds
- **link**: the side and port range rows read the median of three connects, so one slow round trip no longer fails a correct selector
- **BREAKING** **kmodcov**: the shipped kmodcov sources stop citing otto's test fixtures
- **scripts**: a docs capture keeps no trailing spaces


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **gate**: stability lanes run once in the changed area, and nox-unit-repeat is left to CI
- **matrix**: re-measure the bed support matrix
- **gate**: a tree that passed gate-fresh is not gated again at the push
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix


## [0.17.0] - 2026-10-19

### Added

- **BREAKING** **config**: one project vocabulary — OTTOPATH, project, project root
- **BREAKING** **config**: OTTO_SUT_DIRS splits on the OS path separator only; a comma is part of a path
- **BREAKING** **release**: releases run every excluded lane once, and a census proves no test is left out
- **BREAKING** **docker**: a declared container that is not running fails fast instead of being started; host -> docker removed
- **BREAKING** **host**: hosts are built from a validated, prepared record, and a host class and its spec are checked as a pair
- **BREAKING** **registry**: every registry runs on one strict engine, with the legacy allowances gone
- **BREAKING** **context**: otto.invocation holds run state and loop-owned hosts; the context carries the repos
- **monitor**: the live stream declares its own format
- **host**: a Unix host spec's creds are optional
- **BREAKING** **api**: declare otto's public surface; the API golden becomes the v2 dump (#590)
- **release**: one release event model, and a correction for a missing mark
- **testing**: conformance helpers check what registration asks, and the cookbook stops teaching refused calls (#602)
- **config**: fleet_of_interest answers a project's fleet without walking it
- **BREAKING** **projects**: -E takes a switched-off project's hosts out of play
- **BREAKING** **reservations**: one report, read by every reservation check
- **BREAKING** **docker**: one use-case, one parent — --parent names the host, or docker_priority ranks it
- **docker**: TAB completes from declared names and what the daemon last said
- **context**: open_context selects the product variant, as --field/--debug do
- **BREAKING** **docker**: the curated verbs print docker's output over otto's resolution
- **BREAKING** **session**: otto.session -- the library path makes every decision the CLI makes
- **BREAKING** **cli**: --log-level knows its levels and completes them in the case you type
- **BREAKING** **products**: one definition per product, and a debug/field variant the run selects
- **suite**: RunOptions refuses a cov_report_dir that is or contains cov_dir
- **BREAKING** **init**: otto init's doctor and scaffolder are the otto.init library
- **BREAKING** **host**: host ids are kebab-case at every seam
- **BREAKING** **docker**: compose up is docker compose up — it builds only with --build
- **run**: a dry run of install, uninstall and install-tools shows every step
- **run**: say what happened to each product on each host
- **BREAKING** **docker**: a build names, tags and reports images exactly as docker does
- **cli**: --list-products and --list-tools show what each host gets
- **logger**: write failure tracebacks with local variables to both log files
- **BREAKING** **monitor**: otto monitor and otto test --monitor share one monitor library
- **BREAKING** **coverage**: the coverage verbs own their rules; one public entry point per verb
- **BREAKING** **docker**: the docker verbs align with docker; build and teardown have one owner
- **BREAKING** **kmodcov**: dump and reset move from debugfs to sysfs; interface 2
- **kgcov**: kernel compatibility ladder, 2.6.32 to 6.17 proven per kernel
- **BREAKING** **suite**: run options own their rules; the coverage report has one owner
- **test**: the test docs speak pytest, and the scaffold leads with @otto.options(verbs=[...])
- **BREAKING** **test**: tests are plain pytest, options register per verb, and pytest is the only source of test names
- **BREAKING** **tunnel**: otto tunnel check proves a tunnel path end to end
- **BREAKING** **tunnel**: UDP tunnels carry UDP between hops; --idle-timeout opts in
- **BREAKING** **host**: console term — serial consoles behind a telnet server
- **link**: otto link check
- **BREAKING** **context**: ctx.cov — coverage awareness on OttoContext
- **link**: port ranges, --side, and nesting-or-collide selectors


### Changed

- **utils**: the unused path-list splitter goes
- **BREAKING** **bootstrap**: the composition root moves up and tach forbids import cycles
- **bootstrap**: the composed state and the fleet leave the import cycle
- **reservations**: the reservation gate reads the active run and leaves the import cycle
- **labs**: the lab model and its loader move into otto.labs, which leaves the import cycle
- **settings**: the runtime settings types move into the foundation scope module; creds, inventory, link and models leave the import cycle
- **BREAKING** **declared**: the composed repos move into a catalog in otto.declared; host and check leave the import cycle
- **make**: make coverage's main leg runs one worker more than the CPU count
- **nox**: the 3.14 hostless lane runs without coverage
- the test suite stops redoing work it already did, and reports its slow unit tests
- **arch**: host specs move into otto.host, the impairer contract into otto.link.params; host -> models and models -> link removed
- **arch**: the instruction catalog leaves the cycle, and otto's six are declared through a slot
- **arch**: internal imports skip facades, the monitor's lower files are declared, and the completion cache stops importing the CLI
- **BREAKING** **kmodcov**: otto_kgcov becomes otto_kmodcov, one name for module coverage in any format
- **BREAKING** **instructions**: instruction registration leaves otto.cli
- **startup**: the shim drops the console script's directory from sys.path
- **BREAKING** each command pays only for its own verb
- **BREAKING** ordinary commands stop paying for the completion cache and test suites


### Dependencies

- **deps**: bump wouter from 3.11.0 to 3.12.0 in /web
- **deps-dev**: bump ty from 0.0.83 to 0.0.84
- **deps**: bump @xyflow/react from 12.11.6 to 12.12.0 in /web
- **deps-dev**: bump the vitest group in /web with 2 updates
- **deps-dev**: bump hypothesis from 6.168.1 to 6.168.3
- **deps-dev**: bump @types/node from 26.6.2 to 26.6.3 in /web
- **deps-dev**: bump knip from 6.37.0 to 6.38.0 in /web
- **deps-dev**: bump ruff from 0.16.8 to 0.16.9
- **deps**: bump aioftp from 0.28.0 to 0.28.3
- **deps**: bump telnetlib3 from 5.0.0 to 5.0.1
- **deps-dev**: bump git-cliff from 2.13.1 to 2.14.2
- **deps-dev**: bump hypothesis from 6.168.0 to 6.168.1
- **deps-dev**: bump jsdom from 30.1.0 to 30.1.1 in /web
- **deps**: bump @untitledui/icons from 0.0.22 to 0.0.23 in /web
- **deps-dev**: bump @types/node from 26.6.1 to 26.6.2 in /web
- **deps-dev**: bump knip from 6.36.0 to 6.37.0 in /web
- **deps**: bump astral-sh/setup-uv from 10.1.0 to 10.2.0
- **deps-dev**: bump ty from 0.0.82 to 0.0.83


### Documentation

- **session**: RequiredProject.reason's docstring is prose, not a type
- **spec**: amend the registry catalog's Ref-inside-a-check ruling for #634
- **plan**: #649 landing 1 — OTTOPATH, project and project root
- **spec**: #649 — one vocabulary: OTTOPATH, project, project root, workspace
- **spec**: the import-cycle ratchet retires; tach forbids cycles alone
- **spec**: #590 P9b — the run context's own module, discovery's re-export, the composing routes and the measured import cost
- **spec**: #590 P9a — the fleet's home, the composing call, the empty ratchet and the measured import cost
- **spec**: #590 P8 — the active run's home, the layer count and the measured import cost
- **gates**: the scoped gates apply to the commits that persist on main; a squash branch gates once, at its tip
- **spec**: #590 P7 — the lab model's home, the layer count and the measured import cost
- **spec**: #590 P6 — the settings types' home, the carve's edges and the measured import cost
- **spec**: #566 Q9 — the chaos lanes leave the release campaign
- **spec**: the completion snapshot lives in otto.registry, and D2 composes nothing
- **spec**: #566 batch 2 — the stability ladder stays opt-in; release runs the campaign once
- **spec**: #566 batch 2 — test burden and gating policy design
- **spec**: placement and phases records what building P4 changed
- **arch**: the module overview says which arrows it leaves out and points to the table for all of them
- **spec**: placement and phases records what building P3 changed
- **spec**: placement and phases records what building P2 changed
- **spec**: placement and phases records what building P1b changed
- **spec**: placement and phases §5.3 records what building the string audit changed
- **spec**: placement and phases, the design that ends #590's import cycle
- **spec**: note that the loader's interim validation call is gone
- **spec**: run flags reach the context only by policy=; an expired drain abandons closes it cut short
- **monitor**: the stream fragment's docstring names its declared format
- **spec**: the live stream is a declared format
- **todo**: name the renamed host hooks
- **docs-api**: factory_default states what it shows, not what an alias builds
- **todo**: #590 P1 has landed
- **spec**: appendix G retires the UnixHostSpec deep path #602 taught
- **todo**: the three before-P1 commits of #590 have landed
- **spec**: spec 3b settles host construction and spec validation, approved
- **spec**: specs 2, 3a and 4 of the #590 series, approved
- **spec**: the specs name the modules that do the work, by symbol not line
- **spec**: a callable without a readable signature is refused, never a value
- **spec**: a call kind is recorded only for shapes it is certain of
- **spec**: the dump archives only its inputs, states cost in file ops, and settles four producer edges
- **spec**: a partial and a bound builtin class dump the same on every interpreter
- **spec**: a versioned format declares what it reads and writes; dropping a version is a break
- **spec**: the golden records each public binding's shape, regenerated per commit
- **spec**: once the golden is v2, no commit or merge takes it back
- **spec**: every #590 phase accounts for its file operations
- **spec**: otto declares its public surface, then changes paths in one cutover
- **todo**: the user-feedback file names the issue for each open item
- **todo**: the user-feedback file records where every docker item stands
- **spec**: one reservations report, read by every reservation check
- **spec**: docker verbs — one use-case, one parent; --on becomes --parent
- **feedback**: add system architecture review from Codex
- **spec**: the curated docker verbs print docker's output over otto's resolution
- **spec**: otto.session — the library path makes every decision the CLI makes
- **spec**: otto init's doctor and scaffolder become a library
- **spec**: the variant is a ContextVar and DeclaredProduct has its own module
- **spec**: products are defined once, subclass a public base, and carry a debug/field variant
- **todo**: the host-id delimiter decision is done
- **spec**: the collision message names each side by element, board, slot and ip
- **spec**: host ids are kebab-case end to end; a collision is refused naming both
- **todo**: the docker section records what landed and what is filed
- **todo**: the install preview and the product listing close walk item 8
- **spec**: the install preview shows every step a dry run would take
- **logging**: explain Rich markup in log messages
- close four first-run gaps found reading from the docs index
- **config**: make splitting lab data across files and directories findable
- show terminal snapshots at 100 columns
- add a copy button to every code block
- **spec**: otto monitor and otto test --monitor share one monitor library
- **todo**: record the first naive-reader walk of the docs
- **todo**: the design items from the first user feedback
- **todo**: kickoff briefs for the parallel thin-CLI items
- **todo**: periodic review 2026-09-29 — sprint quality audit
- **spec**: every kgcov build column compiles in its kernel's own era
- **spec**: otto_kgcov builds from 2.6.32 on, proven per kernel
- **spec**: what a narrower loop pin can and cannot share
- **spec**: otto test runs on one session loop by default
- **spec**: module_dir keeps the test-directory path, plain functions own a loop, dry runs build options
- **spec**: checks sweep leftovers by age, and concurrent checks are safe
- **spec**: tests become plain pytest and options register per verb
- **cookbook**: share host connections across tests at each pytest scope
- **spec**: record the before numbers; #457 follows knowingly
- **spec**: each command pays only for its own verb
- **spec**: pin the dispatch argv and five Part 3 mechanics
- **spec**: the completion cache gets its own architecture page
- **spec**: a cache rebuild walks the test corpus once
- **spec**: ordinary commands stop paying for completion and test suites
- **spec**: tunnels never time out unless asked; --idle-timeout opts in
- **spec**: UDP tunnels carry UDP between hops; tunnel check amendments
- **spec**: otto link check and otto tunnel check
- **spec**: port-range and side-scoped impairment selectors
- **specs**: console term for serial consoles behind a telnet server


### Fixed

- **BREAKING** **init**: a new project's scaffold says project, not repo
- **BREAKING** **config**: a dependency on a refused name says it was refused
- **tunnel**: a cut-off handshake drain is not lost to the script killing its watchdog
- **BREAKING** **session**: a failed project an active project requires is fatal, even when excluded or out of scope
- **BREAKING** **registry**: a Ref first imported inside a registry check imports whole
- **monitor-web**: a snapshot with more than ~125k metric rows no longer dies in the parser
- **chaos**: the BusyBox chaos target takes its element name from the Element, not a stripped key
- **link**: live check judges ask whether an option applied, not how precisely
- **BREAKING** **context**: scopes never widens silently
- **docs**: a None-defaulted CLI parameter shows one None
- **docs**: the raw ~otto. leak rule ignores quoted string defaults
- **docs**: an Annotated default factory shows the class it builds
- **host**: embedded hosts build their connections through the term registry (#601)
- **cli**: reset the invocation's context and variant when Click closes it
- **BREAKING** **test**: a named run collects every test file; the test-names cache never narrows it
- **test**: the inner pytest session no longer depends on dev-only or auto-loaded plugins
- **host**: docker_priority is a strict integer, and the key alone needs docker_capable
- **suite**: a refused coverage run never clears an overwrite destination
- **cli**: show plain-language --help for run, monitor, host verbs and more
- **docker**: print the use-case inventory under `--dry-run`
- **docker**: show each provider displacement once in `docker compose up`
- **host**: a host that cannot be reached fails with one line, not a traceback
- **docs**: the Ref example registers a free name; the API golden lists what the docs teach
- **scripts**: end every release watch on a SUCCESS or FAILED line


### Maintenance

- **matrix**: re-measure the kmodcov matrix
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support and kmodcov matrices
- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix
- codify the session's lessons -- import rules in lint-arch, a docs-capture lock, one Repo test double, and a module dependencies page
- **lint-arch**: ban hidden CLI options
- **vagrant**: increase dev VM's disk to 90 GB
- **vagrant**: give the dev VM an 80 GB disk


## [0.16.1] - 2026-09-24

### Added

- **host**: per-host SSH algorithms, connect visibility, and a 2012 dropbear to prove them


### Documentation

- **busybox**: register dropbear 2012's SSH string cap as a known gap


### Fixed

- **docs**: explain `partly broken` on the support matrix page


### Maintenance

- **hooks**: drop the Assisted-by prompt from prepare-commit-msg
- **matrix**: re-measure the kgcov matrix
- **matrix**: re-measure the bed support matrix
- **scripts**: watch a running `make release` from outside its terminal


## [0.16.0] - 2026-09-23

### Added

- **cli**: otto host <id> <verb> --user tab-completes to the logins the host accepts
- **BREAKING** **host**: otto host <id> exec replaces run as the host CLI verb, and reaches every user


### Documentation

- **spec**: host --user completes to the logins the host accepts
- **spec**: exec is the host CLI verb, and it reaches every user


### Fixed

- **test**: every --count soak names the files it soaks
- **build**: the src doctest lanes strip OTTO_* and turn live logging off
- **test**: import-budget children start in a private cwd, not the caller's


### Maintenance

- **matrix**: re-measure the kgcov matrix
- **matrix**: re-measure the bed support matrix


## [0.15.0] - 2026-09-21

### Added

- **BREAKING** **host**: one stage_dir for every product kind, resolved against the host's default_dest_dir
- **cov**: a per-host toolchain.lcov_args carried to every lcov capture of that host's data
- **kgcov**: the library ships in the wheel; kmod and kgcov dev-tool kinds load it on demand
- **kgcov**: a published compatibility matrix for the otto_kgcov toolchain proofs
- **cov**: read each product's counters with the gcov its .gcda stamp names
- **kgcov**: any gcc, clang, and other kernels or ISAs
- **host**: docker_image product kind
- **host**: kmod product kind and the otto_kgcov coverage runtime
- **BREAKING** **host**: rename the file kind to shell; Product coverage hooks; archive artifacts scan unknown; load takes insmod params
- **BREAKING** **cov**: coverage and logs are per product — cov_dir, one run tree, a product filter, instrumentation detection
- **cov**: Ctrl+K search palette with a report-wide text index and function jump


### Dependencies

- **deps-dev**: bump the vitest group across 1 directory with 2 updates
- **deps-dev**: bump tach from 0.35.0 to 0.35.1
- **deps-dev**: bump @testing-library/dom from 10.4.1 to 10.4.2 in /web
- **deps-dev**: bump jsdom from 30.0.1 to 30.1.0 in /web
- **deps**: bump tailwind-merge from 3.6.0 to 3.7.0 in /web
- **deps-dev**: bump knip from 6.35.1 to 6.36.0 in /web
- **deps-dev**: bump @types/node from 26.5.0 to 26.6.1 in /web
- **deps-dev**: bump vite from 8.2.2 to 8.3.0 in /web
- **deps-dev**: bump @biomejs/biome from 2.5.12 to 2.5.14 in /web
- **deps**: bump astral-sh/setup-uv from 10.0.1 to 10.1.0
- **deps-dev**: bump ty from 0.0.79 to 0.0.82
- **deps-dev**: bump ruff from 0.16.6 to 0.16.8
- **deps**: override lightningcss to 1.33.0 for ::highlight() support


### Documentation

- **spec**: the kgcov distribution spec matches what landed
- **spec**: otto_kgcov distribution and the kernel-module dev-tool kinds
- **spec**: the kgcov matrix spec matches what landed
- **spec**: the stamp rule has two consumers, the capture tail and the reporter
- **spec**: the kgcov matrix leaves the bed's gcov to discovery
- **spec**: a record that names only a sysroot is explicit about gcov
- **spec**: the otto_kgcov compatibility matrix
- **spec**: the named error lives in otto.host.errors
- **spec**: a record that names only an lcov is silent about gcov
- **spec**: the gcov that reads a product's counters comes from the data's own stamp
- **cov**: show tiers, runs, pins, the legend and asserted coverage
- **monitor**: lead with a clipped metrics shot and add element and events views
- **spec**: correct the gcc-mismatch outcome, the sentinel alignment and the cross-link proof
- **spec**: the product-kinds §6.2 API block shows the constructor-walk signature
- **spec**: the release comes from include/config/kernel.release, not make kernelrelease
- **spec**: otto_kgcov registers through constructors; two backends
- **spec**: the cross build proves the link on a tree with no Module.symvers
- **spec**: clang's kernel-header records need lcov to ignore unreadable sources
- **spec**: the kgcov matrix names each compiler's gcov in the bed hosts' toolchain
- **spec**: the dev VM is arm64, so the x86_64 cross build is a real one
- **spec**: kgcov consumer macros keep their spelling; matrix knobs are env vars
- **spec**: the kgcov toolchain proofs run in a release-invoked lane
- **spec**: otto_kgcov registers constructors itself, so any gcc or clang works
- **reorg**: fold the User Guide into the CLI reference's host pages
- **reorg**: dissolve the Python library section into the Cookbook
- **library**: correct examples and cred params that disagree with otto
- **library**: keep the Python library and Cookbook to what and how
- **cli**: state --probe once on the dry-run page
- **cli**: drop the duplicated selection-run sections
- **config**: keep Configuration and the host guide to what and how
- **cli**: keep the remaining CLI reference to what and how
- **cli**: keep the coverage, host and monitor reference to what and how
- **getting-started**: keep Getting Started, Installation and the overview to what and how
- **getting-started**: dissolve the Docker services tour
- **getting-started**: fold "Running things" into the Worked Example
- **reorg**: gather the library recipes into a top-level Cookbook
- **reorg**: move startup performance into the architecture tree
- **reorg**: promote the configuration pages to a top-level tree
- **reorg**: promote the CLI reference to a top-level tree
- **spec**: each repo5 e2e ensures only its own family's artifacts
- **spec**: only pull = true is refused on a tarball entry
- **spec**: the container image is built from sources committed under tests/repo5
- **spec**: a docker tarball answers unknown under the archive rule; pull is refused on a tarball
- **spec**: a kmod artifact is transferred by load, not staged
- **spec**: the kmod e2e bullet matches what the run asserts
- **spec**: the demo module lives in tests/repo5 and builds in place
- **spec**: consumer.mk delegates ordering and symvers to the consumer; both topn stubs
- **spec**: the retired kind name is refused at lab ingest, not settings parse
- **spec**: product kinds -- library accumulator semantics, repo5, bed facts, headers provenance
- **spec**: product kinds -- rename file to shell, add kmod and docker_image, coverage hooks, otto_kgcov runtime
- **spec**: per-product coverage and logs -- cov_dir, one run tree, product filter, instrumentation detection
- **spec**: coverage report search — ⌘K palette, report-wide text index, function jump


### Fixed

- **test**: test processes never write bytecode into the editable source tree
- **test**: the collector tests count ticks on a virtual clock, never inside a wall-clock window
- **web**: a synthetic click no longer leaks react-aria's virtual interaction modality between AppShell tests
- **test**: the env passthrough e2e no longer waits on a real pip resolve against the index
- **monitor**: the force_stop shutdown path no longer prints a CancelledError on teardown
- **test**: the dashboard teardown tests no longer inherit a running event loop
- **test**: the session-concurrency property test's timeout is sized to its 30-example campaign
- **test**: the interval-floor tick check bounds duration, not a window
- **test**: the toolchain arms patch the version probe, not its parse
- **ci**: drop the empty colour env vars before Node sees them
- **test**: the import-budget listdir counter gates directories, not calls
- **cov**: BRDA block ids carry lcov's exception tag; exception branches are dropped
- **test**: the concurrency fake answers the recovery probe, and its property test drops its last wall clock
- **cov**: keep Ctrl+K live across loading, navigation and first paint


### Maintenance

- **matrix**: re-measure the bed support matrix
- **BREAKING** **matrix**: the library row is keyed library-loaded-on-demand, re-measured under its name
- **web**: react, react-dom and their types move to 19.3.0 together
- **matrix**: the kgcov compatibility matrix re-measured with the library as a dev tool
- **matrix**: the kgcov compatibility matrix's first measured state


## [0.14.0] - 2026-09-15

### Added

- **BREAKING** **host**: otto host <id> probe surveys every protocol on every family
- **tls**: otto.tls — the OS trust store for any HTTPS client
- **BREAKING** **host**: per-protocol credential scope; the host-level user pin is gone
- **BREAKING** **inventory**: verify NetBox against the OS trust store; remove [inventory] verify


### Documentation

- **spec**: the survey dials a declared port before any login; hop channel refusals; bed shapes
- **spec**: host probe protocol survey — in-session inventory, port discovery, options pins
- **spec**: otto.tls — mTLS stays out of scope as a feature, not as behaviour
- **spec**: per-protocol credential scope
- **specs**: otto.tls — the OS trust store for every HTTPS client
- **specs**: system trust store design


### Fixed

- **shim**: do not trust a completion marker dated in the future


### Maintenance

- **matrix**: re-measure the bed support matrix


## [0.13.0] - 2026-09-13

### Added

- **BREAKING** **project**: per-repo options on project instructions


### Documentation

- **bed**: document the two Zephyr 3.7 console defects, kept on purpose
- **spec**: project instructions — per-repo options on orchestrated instructions


### Fixed

- **host**: quiesce a single-client console before releasing a failed handshake
- **monitor**: stop accepting a turn before force_stop closes the listeners


### Maintenance

- **matrix**: re-measure the bed support matrix


## [0.12.2] - 2026-09-12

### Changed

- **logger**: resolve level names through setLevel, not the deprecated getLevelName


### Dependencies

- **deps-dev**: bump ty from 0.0.77 to 0.0.79
- **deps-dev**: bump @biomejs/biome from 2.5.11 to 2.5.12 in /web
- **deps-dev**: bump knip from 6.34.0 to 6.35.1 in /web
- **deps-dev**: bump ruff from 0.16.5 to 0.16.6
- **deps-dev**: bump @types/react-dom from 19.2.5 to 19.2.7 in /web
- **deps-dev**: bump @types/node from 26.4.1 to 26.5.0 in /web
- **deps-dev**: bump hypothesis from 6.167.1 to 6.168.0
- **deps-dev**: bump the vitest group in /web with 2 updates
- **deps-dev**: bump types-requests
- **deps**: bump wouter from 3.10.0 to 3.11.0 in /web
- **deps**: bump the react-aria group in /web with 2 updates
- **deps**: bump sse-starlette from 3.4.8 to 3.4.11


### Documentation

- **spec**: refresh the readiness-failure message quoted in the history-suppression spec
- **tunnel**: don't cross-reference private constants from rendered docstrings
- **spec**: amend tunnel 2b §6.2/§6.4 for the carrier-port race


### Fixed

- **session**: a stalled handshake names the console, not the device
- **tunnel**: a failed post-add verify names what holds the port
- **tunnel**: allocate carrier ports above the kernel's ephemeral range


### Maintenance

- **matrix**: re-measure the bed support matrix


## [0.12.1] - 2026-09-11

### Added

- **host**: put/get move a batch concurrently behind concurrent=True / --no-concurrent, bounded per protocol
- **host**: put/get transfer a directory tree behind recursive=False / -r on every POSIX family


### Documentation

- **spec**: concurrent transfers — every file attempted in both modes, a per-protocol cap on scp/sftp/nc
- **spec**: recursive put/get — a directory tree behind -r on every POSIX family


### Fixed

- **nc**: root NcPortSharedError at OttoError; the legacy nc put mocks answer the listener check with a count
- **nc**: refuse a remote port another process shares; the listener check counts, the scan starts at a random offset


### Maintenance

- **matrix**: re-measure the bed support matrix


## [0.12.0] - 2026-09-10

### Added

- **BREAKING** **cli**: --as-user becomes --holder
- **host**: has_bash is on the Host protocol
- **api**: otto.Status is a sanctioned export
- **host**: the Host protocol names app_shell, as_user, switch_user and current_user
- **testing**: assert_host_conforms and assert_transfer_backend_conforms — a third party proves its class before an upgrade lands
- **BREAKING** **host**: every host family declares what user=, progress and identity it supports


### Changed

- **BREAKING** **host**: drop the unread log_stdout lab key
- **host**: one Expect alias
- **host**: has_bash and _session_mgr live on BaseHost
- **BREAKING** **host**: one home per host field — BaseHost and RemoteHost declare the shared fields once


### Documentation

- **todo**: follow-up — extend harness-bounds Part A to per-test timeout marks
- **todo**: follow-up — golden must carry parameter names for every public callable
- **todo**: host follow-ups record — status after the rulings landed; item 19 (golden blind to keyword renames)
- **specs**: host-field spec no longer lists the removed log_stdout key
- **BREAKING** import Status from otto
- **todo**: Host API follow-ups disposition record (review item 10)
- **host**: the custom-host-classes page tells the dataclass truth
- **specs**: host-field spec — approved; widen the Host protocol by the four BaseHost-only members
- **specs**: host fields get one home each — design for Tier 2 item 11


### Fixed

- **test**: stop the fanout flake — a runaway guard that could neither stop the test nor report itself
- **lifecycle**: the teardown deadline runs from the arming signal, not from the last byte
- **lifecycle**: the phase re-claims the signal-wakeup fd when it arms, and seeds what it missed
- **lifecycle**: a command nested in a phase defers to it instead of disarming it
- **host**: refuse exec(user=…) above the dry-run arm so a dry run does not decline a call the family can never honour


### Maintenance

- **matrix**: re-measure the bed support matrix
- **matrix**: re-measure the bed support matrix


## [0.11.0] - 2026-09-07

### Added

- **BREAKING** **reservations**: fail a backend that hands back a lapsed booking
- **BREAKING** **reservations**: one query, one object, every backend reports time
- **BREAKING** **init**: otto init --lab scaffolds lab.json + inventory.json + creds.json (0600) with live [inventory]/[creds] tables
- **inventory**: creds compose across lab.json, inventory record and creds store by login — lab file wins, field by field, and its order is the login order
- **BREAKING** **inventory**: creds_file under [inventory] is refused with a pointer to [creds]; CredsOverlay(inner, store=…) replaces path=
- **creds**: [creds] table + register_creds_backend() — credentials by inventory key from a pluggable store; json ships
- **docker**: container hosts know their parent-side mount paths
- **cli**: add -t short option for --show-time
- **suite**: per-iteration test_dir for stability runs
- **host**: session-setup hooks and landing frames, raw landing included
- **BREAKING** **host**: Element object; host ids and names from the element name, board, and slot
- **test**: --random/--no-random and --seed make test order a declared, reproducible choice
- **reservations**: ReservationBackendBase, the official base class for backends
- **cli**: bash TAB is answered by a stdlib shim from a self-describing cache entry
- **BREAKING** **host**: `su -` by default, and offer the password only when asked
- **cache**: `otto cache info` says what completion dropped, and why


### Changed

- **reservations**: one home for the "held right now?" predicate
- **gate**: pre-push finishes inside the SSH connection it depends on
- **types**: fix 23 of 29 unsound-assignment sites ahead of the ty 0.0.75 bump


### Dependencies

- **deps-dev**: bump @testing-library/user-event in /web
- **deps-dev**: bump @types/node from 26.3.0 to 26.4.1 in /web
- **deps-dev**: bump @testing-library/react in /web
- **deps-dev**: bump knip from 6.32.2 to 6.34.0 in /web
- **deps-dev**: bump ty from 0.0.75 to 0.0.77
- **deps**: bump the react-aria group in /web with 3 updates
- **deps-dev**: bump hypothesis from 6.165.10 to 6.167.1
- **deps-dev**: bump @biomejs/biome from 2.5.10 to 2.5.11 in /web
- **deps**: bump typer from 0.27.1 to 0.27.2
- **deps-dev**: bump @vitejs/plugin-react from 6.1.0 to 6.1.1 in /web
- **deps-dev**: bump ruff from 0.16.4 to 0.16.5
- **deps**: bump @xyflow/react from 12.11.5 to 12.11.6 in /web
- **deps-dev**: bump pytest-randomly from 4.1.0 to 5.0.0
- **deps**: bump pydantic from 2.13.4 to 2.13.5
- **deps-dev**: bump @jridgewell/sourcemap-codec in /web
- **deps**: bump requests from 2.32.5 to 2.34.2
- **deps-dev**: bump json-schema-to-typescript in /web
- **deps-dev**: bump ast-grep-cli from 0.45.2 to 0.45.3
- **deps-dev**: bump ty 0.0.73 -> 0.0.75, inline-ignore the 6 residual unsound-assignment sites


### Documentation

- **reservations**: date the format example in the future, not the past
- three files, one key, one order — the [creds] store and the layered creds merge
- **spec**: creds store, layered creds, three-file otto init scaffold
- **spec**: container hosts know their parent-side mount paths
- periodic repo health report
- stale-prose sweep from the 2026-09-02 periodic review


### Fixed

- **conformance**: read the clock before the fetch, not after the answer
- **docs**: let the page grid flex with wide displays
- **test**: the seed-announcement tests evict their inner suite module
- **reservations**: a present [reservations] table must name its backend
- **import-budget**: full-path surface caps carry headroom again
- **cli**: `otto host --list-hosts` loads the lab inline instead of tracebacking
- **completion**: resolve the host inventory once per process, as dispatch does
- **gate-fresh**: wait for everything the lanes spawned before removing the worktree
- **testing**: lab-repository asserter calls list_host_summaries the way production does
- **host**: show_progress joins the Host protocol — containers forward it to their staging leg


### Maintenance

- **matrix**: re-measure the bed support matrix
- **web**: re-vendor Untitled UI range-calendar — the two-month divider spans full height


## [0.10.0] - 2026-09-03

### Added

- **BREAKING** **cli**: cache management moves to otto cache — root flag removed
- **host**: declared products & dev tools — [[products]]/[[dev_tools]] in settings.toml
- **BREAKING** **host**: unix user= parity — exec/put/get authenticate as the user
- **BREAKING** **host**: uniform user= across the host API — container users
- **BREAKING** **docker**: use-cases — cross-repo compose composition with provider competition


### Changed

- **startup**: file I/O budget — no-import shim, sectioned cache, lazy config, I/O goldens


### Documentation

- **products**: format the register_product_kind fence — lint-python green
- **spec**: cache management — otto cache group, home I/O budget, NFS operation
- **spec**: declared products/tools — implementation amendments to §5, §6, §7
- **spec**: startup I/O budget — shim, sectioned cache, I/O measurement standard
- version in the title, and a banner marking untagged builds
- **agents**: squash-aware gate economy — reduced gates inside a to-be-squashed branch
- **spec**: docker use-cases design — cross-repo composition, provider competition, roles placement


### Maintenance

- **matrix**: re-measure the bed support matrix


## [0.9.0] - 2026-08-31

### Added

- **BREAKING** **logging**: root-logger capture — zero-registration funnel, [logging.levels] floor, one embedder pair
- **reservations**: reaching the runner never needs a slot
- **hosts**: hw_version and sw_version on every host family
- **reservations**: reservable resources at lab, element and host
- **inventory**: host facts from a tool-agnostic layer beneath lab.json v2
- **labs**: lab.json v2 -- a labs table, elements and metadata replace the hosts array


### Changed

- **BREAKING** **suite**: suites go pytest-native — fixtures for everything, an ensure marker, one loop per suite


### Dependencies

- **deps**: bump packaging from 25.0 to 26.3
- **deps**: bump pysnmp from 7.1.28 to 7.1.29
- **deps-dev**: bump @testing-library/user-event in /web
- **deps-dev**: bump @types/react-dom from 19.2.4 to 19.2.5 in /web
- **deps-dev**: bump @types/node from 26.2.0 to 26.3.0 in /web
- **deps**: bump actions/cache from 4 to 6
- **deps-dev**: bump ruff from 0.16.3 to 0.16.4
- **deps-dev**: bump ast-grep-cli from 0.45.1 to 0.45.2
- **deps-dev**: bump vite from 8.2.1 to 8.2.2 in /web
- **deps-dev**: bump @biomejs/biome from 2.5.9 to 2.5.10 in /web
- **deps-dev**: bump monocart-coverage-reports in /web
- **deps-dev**: bump @vitejs/plugin-react from 6.0.5 to 6.1.0 in /web
- **deps**: bump @xyflow/react from 12.11.3 to 12.11.5 in /web


### Documentation

- **readme**: oneshot() was renamed to exec() — update Hosts section
- **spec**: logging root capture — the standard funnel, a noise floor, one embedder call
- **spec**: suites go pytest-native — fixtures, an ensure marker, one loop per suite
- **getting-started**: a worked example built to survive interface change
- **spec**: getting started overhaul -- inventory and reservations pages, follow-ups, findability
- **spec**: getting started overhaul -- a worked example built to survive interface change
- **spec**: the built-in local host is never in play
- **spec**: hw_version and sw_version widen to the base HostSpec
- **spec**: three reservable levels -- lab, element and host
- **spec**: host inventory layer design
- **spec**: lab definition v2 design


### Fixed

- **suite**: class-scoped plugin fixtures are staticmethods — pytest 10 refuses the instance form
- **lab**: an element without an id renders as its name, not ('name', None)
- **init**: the printed next steps name the lab they need
- **suite**: count a test once -- setup and teardown passes are not "passed"
- **env**: parse the installed version before judging it
- **busybox**: the drift detector checks every pin, and says which failure it saw


### Maintenance

- **matrix**: re-measure the bed support matrix


## [0.8.8] - 2026-08-27

### Added

- **transfer**: every backend declares what it promises the progress bar
- **nc**: one universal netcat spelling, size-terminated GETs, nc_dash_n removed
- **release**: re-measure the support matrix during a release, refusing a downgrade


### Documentation

- **spec**: the transfer progress contract
- **todo**: record what the must-fix series closed in the 2026-08-25 review
- **spec**: nc universal spelling — one netcat spelling, size-terminated GETs
- **todo**: periodic review 2026-08-25 — public API, churn, flakiness
- **todo**: two release-time gaps — a stale matrix, and unexecuted air-gap steps


### Fixed

- **busybox**: fetch the artifacts from a release mirror first, busybox.net behind it
- **monitor**: an overflowing SSE subscriber lapses and is told to resync, instead of losing frames
- **busybox**: prove the artifact source at the fetch, not at collection
- **busybox**: prove the artifact source is reachable before a lane needs it


### Maintenance

- **conformance**: updated to reflect progress bar support


## [0.8.7] - 2026-08-25

### Added

- **matrix**: publish what otto can do where, and what proved it
- **env**: the bootstrap dependency preflight — refuse before the run, not during it
- **env**: the otto env command group — create, sync and show the orchestration venv
- **config**: ~/.otto, the workspace home, and the caches that move into it
- **BREAKING** **cov**: exclusion rules that remove lines and branches from the data
- **project**: per-invocation project activation — the labs decide, -I/-E override


### Changed

- **bed**: the labs are named for what they are, not for produce


### Documentation

- **install**: download wheels per interpreter, and gate the claim
- **env**: the dependency preflight, and what it does not cover
- **cli**: the otto env verb tree and the multi-project model
- **spec**: coverage exclusion rules that move the numbers
- **todo**: the integration conftest reaps docker for every test under it
- **spec**: the project switches say what they switch
- **spec**: the workspace home — ~/.otto keyed by workspace at the top
- **spec**: envs live under ~/.otto, otto's user-level home
- **spec**: multi-project activation and environments — two approved designs
- **spec**: the axis dataclass is HostAxes, derived from the built host
- **spec**: a support-matrix cell must name the observable it measured
- **zephyr**: the bed documentation describes the bed that exists


### Fixed

- **hooks**: non-interactive commits get no Assisted-by trailer
- **tests**: sample the history file only after its writer has exited


## [0.8.6] - 2026-08-22

### Added

- **bed**: the BusyBox guests answer on real NICs
- **BREAKING** **bed**: busybox guests become first-party; retire the contrived tier
- **bed**: five per-version busybox qemu guests on test1, behind carrot
- **BREAKING** **labs**: combine lab data from an ordered list of host sources


### Changed

- **cli**: order top-level help by the documented command order


### Dependencies

- **deps-dev**: bump ty from 0.0.72 to 0.0.73
- **deps-dev**: bump ruff from 0.16.2 to 0.16.3
- **deps-dev**: bump the vitest group in /web with 2 updates
- **deps-dev**: bump @biomejs/biome from 2.5.8 to 2.5.9 in /web
- **deps-dev**: bump hypothesis from 6.165.3 to 6.165.10
- **deps-dev**: bump @testing-library/user-event in /web
- **deps**: bump zustand from 5.0.14 to 5.0.15 in /web
- **deps**: bump telnetlib3 from 4.0.5 to 5.0.0
- **deps**: bump input-otp from 1.4.2 to 1.5.0 in /web
- **deps-dev**: bump nox from 2026.8.10 to 2026.8.17
- **deps**: bump uvicorn from 0.52.1 to 0.52.4


### Documentation

- **todo**: file the busybox and chaos-lane items the bed work left open
- **spec**: CI confirms the support matrix, not just the code
- **spec**: test-strategy upgrades and the unix-lab rename
- retarget two stale busybox doc paths left by the page move
- **guide**: the User Guide's CLI section mirrors otto's command tree
- **spec**: the User Guide's CLI section mirrors the command tree


### Fixed

- **tests**: pin the outage banner to the clock, not to navigation time
- **tests,docs**: name carrot's interface now that the bed multi-homed it
- **link**: otto clears everything otto can place
- **tests**: close the fd of a transport built after the reap's last scan
- **typing**: keep decorated verbs' signatures instead of erasing them to Any
- **transfer**: an interrupted transfer cleans up after itself


## [0.8.5] - 2026-08-20

### Added

- **BREAKING** **project**: per-project lab/host scoping — fleet-of-interest universes
- **project**: status --full shows the lab's other axis, and is_uninstalled says it plainly
- **project**: cleanup takes the lab's own leftovers off, and is_clean says so
- **project**: first-party project actions, default instructions, and ensure_* fixtures


### Dependencies

- **deps-dev**: bump @biomejs/biome from 2.5.7 to 2.5.8 in /web
- **deps-dev**: bump nox from 2026.7.11 to 2026.8.10
- **deps-dev**: demote unsound-return-statement, which this ty bump adds
- **deps-dev**: bump ty from 0.0.66 to 0.0.72
- **deps-dev**: bump vite from 8.2.0 to 8.2.1 in /web
- **deps-dev**: bump ast-grep-cli from 0.45.0 to 0.45.1
- **deps-dev**: bump @testing-library/user-event in /web
- **deps**: bump sse-starlette from 3.4.6 to 3.4.8
- **deps-dev**: bump bump-my-version from 1.5.0 to 1.5.1
- **deps**: bump @xyflow/react from 12.11.2 to 12.11.3 in /web
- **deps**: bump pydantic-settings from 2.14.2 to 2.15.0
- **deps**: bump shiki from 4.3.1 to 4.4.3 in /web
- **deps-dev**: bump knip from 6.31.0 to 6.32.2 in /web
- **deps-dev**: bump @types/node from 26.1.2 to 26.2.0 in /web
- **deps-dev**: bump hypothesis from 6.165.1 to 6.165.3
- **deps**: bump starlette from 1.4.0 to 1.6.0
- **deps-dev**: bump pytest-playwright from 0.8.0 to 0.9.0
- **deps-dev**: bump ruff from 0.16.1 to 0.16.2
- **deps**: take setup-uv 10.0.1, not 10.0.0 — the manifest retry is the point
- **deps**: bump astral-sh/setup-uv from 9.0.0 to 10.0.0


### Documentation

- **install**: a dedicated installation page, and the gates that keep it true
- **cov**: the store schema page is a snapshot, and it says v6
- **spec**: first-party project actions and default instructions


### Fixed

- close the four follow-ups the scoping review parked
- **project**: close the review debts from the first-party actions branch


## [0.8.4] - 2026-08-16

### Added

- **BREAKING** **dry-run**: a dry run contacts no device, and says what it would do
- **BREAKING** a dry run contacts no device, and says what it did not check
- **host**: sftp cannot be pre-checked, so its failure is named instead
- **BREAKING** **host**: the nc GET refuses a device whose own nc rejects `-N`
- **BREAKING** **host**: the scp backend refuses a device measured to have no scp
- **host**: shutdown picks the spelling the device has, and reports the answer
- **host**: the shell backend transfers over uu where the device has no base64
- **host**: recon once with `otto host <id> probe`, then pin and pay nothing
- **host**: Userland answers "has applet X", in one round trip for all of them
- **busybox**: Tier 3 over real ssh, and the userland gaps declared once
- **host**: a shell-only transfer backend, so BusyBox devices can move files
- **host**: BusyBox host support phase 3 — the ash frame and the busybox profile
- **host**: ask the device what its userland can do, instead of assuming
- **quality**: a gate now reproduces its own CI twin's environment, in a pristine worktree
- **quality**: library failures carry their domain, and unreachable is not failed
- **quality**: readiness is an event, and startup failure reaches the waiter
- **quality**: poll-until-deadline has one spelling, and expiry is never silent
- **quality**: the subprocess env dance and the path anchors each live once
- **quality**: a raises-check on ValidationError must name the field it means
- **quality**: a raises-check on typer.Exit must name the code it expects
- **quality**: the hermeticity strip has no back door — conftest env writes are gated at the import/runtime boundary
- **quality**: a dead probe now says so — the chaos oracles stop reading error text as a clean bed
- **quality**: retry means retried — one implementation, evidence, and a ban on lidding our own flakes
- **cli**: remote path tab completion for host get/put, reservation-gated
- **quality**: the gates can now see the tests, and the lanes stop lying
- **quality**: the two house rules that were only prose are now gates
- **link**: say why a link cannot be impaired, instead of a bare n/a


### Changed

- **host**: the shell backend's chunk loop is a codec, and base64 moves onto it unchanged
- **host**: the gap registry records PATHS, so a coverage hole cannot hide
- **BREAKING** **bootstrap**: discover() returns a DiscoveryResult, not a 3-tuple


### Dependencies

- **deps**: bump react-aria-components from 1.19.0 to 1.20.0 in /web
- **deps**: bump @internationalized/date from 3.12.2 to 3.12.3 in /web
- **deps-dev**: bump ty from 0.0.64 to 0.0.66
- **deps**: bump fastapi from 0.140.13 to 0.141.1
- **deps-dev**: bump pyinstrument from 5.1.2 to 5.1.3
- **deps-dev**: bump vite from 8.1.5 to 8.2.0 in /web
- **deps**: bump react-aria from 3.50.0 to 3.51.0 in /web
- **deps-dev**: bump hypothesis from 6.163.0 to 6.165.1
- **deps-dev**: bump @types/react-dom from 19.2.3 to 19.2.4 in /web
- **deps**: bump typer from 0.27.0 to 0.27.1
- **deps**: bump uvicorn from 0.52.0 to 0.52.1
- **deps-dev**: bump @testing-library/user-event in /web
- **deps**: bump pysnmp from 7.1.27 to 7.1.28
- **deps-dev**: bump knip from 6.29.0 to 6.31.0 in /web
- **deps**: bump starlette from 1.3.1 to 1.4.0
- **deps-dev**: bump @vitejs/plugin-react from 6.0.4 to 6.0.5 in /web
- **deps-dev**: bump @biomejs/biome from 2.5.6 to 2.5.7 in /web
- **deps-dev**: bump @types/react from 19.2.17 to 19.2.18 in /web
- **deps-dev**: bump ruff from 0.16.0 to 0.16.1
- **deps**: bump aioftp from 0.27.2 to 0.28.0


### Documentation

- **todo**: rescue the dry-run workstream's open items from scratch
- **todo**: add plans for default instructions and host method improvements
- **todo**: add plans for distributed lab host definitions
- **spec**: the dry-run contract -- validate-and-stop by default, previews by opt-in
- **todo**: reboot ignores dry run entirely, and the sweep repeats its caveats
- **todo**: dry-run discards the caller's log mode, so quiet payloads get echoed
- **host**: the two open base64 paths stay open, and now carry the measurement
- **todo**: queue the shell encoding restructure alongside the uu codec
- **todo**: uu is a container format, so it needs the opposite loop from base64
- **todo**: the empty-lane-leg gate is built, and why the obvious one would not have been
- **host**: install/stage was cleared by reasoning, so it is untested now
- **todo**: criterion 7 is closed -- CI proved the three preconditions
- **todo**: track what phase 5 left open, with the evidence for each
- **gates**: the xdist complement is not gated, and never was
- **todo**: correct the record on `no such table: context` + xdist INTERNALERROR
- **spec**: the testing-infra review, and the fix-with-gate plan that burns it down
- **architecture**: the pages describe the code, and the gates get a page
- **spec**: the docs-alignment design, and what the churn review still owes
- **suite**: suite registration reads the top level, and now says so
- **errors**: the OttoError convention says what it actually covers


### Fixed

- **test**: two workers fetching one BusyBox artifact stop sharing a temp file
- **host**: a dry run cannot ask, so it settles nothing and pins nothing
- **BREAKING** **host**: read_file/write_file refuse a device with no base64, instead of blaming the file
- **BREAKING** **link**: --expire on a bash-less host is refused, not reported as success
- **BREAKING** **host**: run() refuses the line ash would truncate, instead of being truncated
- **test**: own the applet symlink targets, and prove the root runs
- **test**: stop the rootfs harness needing an applet to find applets
- **host**: spend the remote sshd's channel budget, don't overrun it
- **host**: end a generation of hop resources, not the transport
- **host**: probe the `timeout` calling convention, not its name
- **host**: release the hop port forward with the port, not with the host
- **host**: reap the remote nc listener; `-w` never bounded it
- **test**: warm the forkserver too, not just the shared-memory arena
- **test**: re-seat the second subprocess capture, and pin the seam
- **host**: close the subprocess transport when a local exec times out
- **test**: read the fixture's commit time as epoch seconds, not strict ISO
- **lifecycle**: sync_phase forces on the second signal even when no handler runs
- **BREAKING** **host**: recovery-timeout rebinds go live, and wall-clock discriminators get a serial lane
- **test**: harness guards fail loud, restore snapshots, and bind what pytest drops
- **test**: the bed-certifying lanes fail loud or pass — never skip
- **test**: the marker rule fails its offender, and cleanup stops eating errors
- **test**: registry discovery is uncached — the count key was identity-blind
- **test**: the SIGWINCH e2e test covered nothing — the child had no ctty
- **test**: a --collect-only session must not trip the browser build gate
- **transfer**: the hop-nc hang dies bounded, and the retry ban is fully armed
- **tests**: the interact e2e must lease the host whose history it dirties
- **bootstrap**: contain a user module that declines to load
- **changelog**: git-cliff must not phone GitHub to render a changelog
- **changelog**: a breaking change is marked, and a scope says what broke
- **labs**: a host summary must agree with the host it summarizes, and cannot stall the shell
- **cli**: stop rich eating brackets out of user-facing errors
- **cli**: a lab-bound command must be async, at the decorator and at invocation
- **completion**: read pytest's python_files the way pytest reads it
- **docker**: stop absorbing exec failures into empty successes
- **docker**: a cached image whose :latest cannot be re-pointed is not a skip
- **completion**: scope link completion to the lab, through the loader's own rule
- **BREAKING** **cli**: an instruction must be async def, and now says so
- **completion**: hash every test source the --tests scan can read


## [0.8.3] - 2026-08-05

### Added

- **BREAKING** **cli**: one seam owns preamble, lifecycle, and rendering
- **cli**: lifecycle bridge at the leaf-invoke wrapper — registration is the opt-in (wave 2)
- **lifecycle**: sync_phase — two-stage interrupt policy for the pytest session (Tier 0.4)
- **quality**: tach + ast-grep architecture gates (lint-arch), bound on push via nox lint


### Changed

- **BREAKING** **host**: the product lifecycle returns Results, and the gate closes
- **BREAKING** **docker**: build results are CommandResults, not (Status, str) pairs
- **labs**: name hosts through the host source, not through lab.json
- one outcome convention — Result-family returns, gated
- **errors**: OttoError root — re-parent otto's public exceptions
- **host**: RemoteHost absorbs the duplicated session-delegation methods
- **BREAKING** **cli**: finish the lifecycle migration — strip and delete async_typer_command
- **core**: move the INSTRUCTIONS registry to otto.instructions (Tier 1.5)


### Documentation

- **spec**: lifecycle uniformity — codify the user contract (plain async def + registration = full policy)
- **spec**: command lifecycle uniformity — policy at the leaf-invoke wrapper, sync_phase primitive for otto test
- **BREAKING** purge SDD execution plans; keep specs (83-audit: 1 deletable)
- **todo**: top-2 TODO refactor feedback + repo-wide churn/design review


### Fixed

- **link**: resolve declared links against the id lab.hosts is keyed by
- **completion**: bound cache staleness for sources the fingerprint cannot see
- **web**: appease Biome's warning tier in the classicScript guard
- **monitor**: one owning seam for open-DB-before-spawn (Tier 0.7)
- **web**: classicScript fails the build when the bundle key vanishes (Tier 0.8)
- **test-harness**: stub tach.pytest_plugin for nested pytester sessions
- **ci**: resolve the three main-push failure classes from issue #193
- **bootstrap**: discovery errors ride the cached tuple; public invalidate() (Tier 0.6)
- **monitor**: first loop escape cancels sibling collection loops (Tier 0.3)
- **monitor**: bound the SSE subscriber queues and the in-memory series
- **host**: EmbeddedHost.close() closes transports even when a session refuses
- **quality**: burn down the architecture gates' initial findings
- **tests**: declare harness env opt-ins so the strip stops eating them


## [0.8.2] - 2026-08-03

### Added

- **vagrant**: provision docker on the dev VM for the loopback chaos venue
- **chaos**: docker + extended-surface chaos, closing the chaos workstream
- **chaos**: tier-3 chaos lane — BedHygiene oracle, seeded injection, live-bed scenarios
- **BREAKING** **settings**: remove the ${sut_dir} template variable
- **chaos**: tier-2 real-signal harness with lifecycle-owned monitor signals
- **host**: truthful two-phase reboot with liveness-gated recovery
- **lifecycle**: guarded teardown chains and shielded compensating actions
- **BREAKING** **cov**: manual-testing coverage overrides and ticket reattribution
- **lifecycle**: canonical run_command entry with two-stage SIGINT/SIGTERM teardown policy


### Changed

- **models**: lazy-export the settings specs; stop counting startup noise (#180)
- **cli**: defer the monitor runtime imports off the --help path (#180)


### Dependencies

- **deps-dev**: bump ty from 0.0.63 to 0.0.64
- **deps-dev**: bump bump-my-version from 1.4.1 to 1.5.0
- **deps-dev**: bump jsdom from 29.1.1 to 30.0.1 in /web
- **deps**: bump fastapi from 0.140.0 to 0.140.13
- **deps-dev**: bump @types/node from 26.1.1 to 26.1.2 in /web
- **deps-dev**: update uv-build requirement from <0.12.0 to <0.13.0
- **deps**: bump uvicorn from 0.51.0 to 0.52.0
- **deps**: bump shiki from 3.23.0 to 4.3.1 in /web
- **deps-dev**: bump @biomejs/biome from 2.5.5 to 2.5.6 in /web
- **deps-dev**: bump hypothesis from 6.161.2 to 6.163.0


### Documentation

- **settings**: document the repo-root path convention; make it hold everywhere
- **todo**: document real life console hang
- **todo**: track the unraisable subprocess-transport flake + prompt-then-freeze reboot consideration
- **todo**: record bootstrap's accumulating discovery errors as a follow-up
- chaos hardening spec + plan 1 (lifecycle core)


### Fixed

- **host**: close the post-timeout recovery leg for a lost connection
- **host**: surface a lost SSH connection as a CommandResult, not a traceback
- **chaos**: resource-slice legs exclude both bed-hostile tiers
- **settings**: anchor relative settings.toml paths to the repo root
- **web**: await the react-aria breadcrumb collection in FilePage's crumbs test
- **tests**: reset otto.bootstrap's module caches between tests
- **import-budget**: keep otto.lifecycle off the CLI --help import paths (#180)
- **docs**: document otto.lifecycle, drop private-typed params from signatures


## [0.8.1] - 2026-07-31

### Added

- **BREAKING** **host**: give every command surface a default timeout
- **web**: raise TS/vitest strictness to Python-tree parity
- **cov**: per-ticket coverage follow-ups — config-hardened git, drift guards, ticket UX
- **BREAKING** **cov**: per-ticket coverage attribution, #/tickets page, and tickets.json export


### Documentation

- **cov**: drop a .gcov artifact claim the pipeline never produced


### Fixed

- **web**: make the tier-1 perf guards deterministic — count work, not time
- **web**: give the series chips an accessible name, un-mute the warning
- **web**: un-hand-edit the vendored slideout scrim, move z-50 to callers
- **cov**: key column claimed a focused context on every page


## [0.8.0] - 2026-07-26

### Added

- **BREAKING** **cov**: delete the Jinja render lane, rename --report to --dir, expand coverage docs
- **cov**: coverage SPA report — covapp replaces the Jinja renderer output
- **cov**: coverage store v4 — run host identity, thresholds, stats vocabulary, ticket slot
- **cov**: manual-coverage validity engine — rename-following anchors, O(1) git batching, supersede
- **deps**: dependency-status panel subtitle, graph pins, root sys.path guard
- **deps**: inter-project dependency management for OTTO_SUT_DIRS repos


### Changed

- **tests**: replace asyncio leak detector heap scan with creation-time registry


### Dependencies

- **deps**: bump react-dom to 19.2.8 alongside react
- **deps**: bump react from 19.2.7 to 19.2.8 in /web
- **deps-dev**: bump ty from 0.0.61 to 0.0.63
- **deps-dev**: bump ruff from 0.15.22 to 0.16.0
- **deps**: bump actions/checkout from 7.0.0 to 7.0.1
- **deps-dev**: bump hypothesis from 6.157.0 to 6.161.2
- **deps-dev**: bump @biomejs/biome from 2.5.4 to 2.5.5 in /web
- **deps-dev**: bump @vitejs/plugin-react from 6.0.3 to 6.0.4 in /web
- **deps-dev**: bump knip from 6.27.0 to 6.29.0 in /web
- **deps**: bump sse-starlette from 3.4.5 to 3.4.6
- **deps**: bump fastapi from 0.139.2 to 0.140.0
- **deps**: bump astral-sh/setup-uv from 8.3.2 to 9.0.0


### Fixed

- **BREAKING** **tests**: webassets consolidation + hermetic unit lane (#175)
- **labs**: normalise unknown lab.json section keys to str before sorting
- **lint**: satisfy ruff 0.16.0 — parenthesize implicit concat, keyword-only wide signatures


### Maintenance

- **githook**: update Opus version to 5


## [0.7.4] - 2026-07-23

### Added

- **host**: keep otto's commands out of shell history (on by default)
- **transfer**: file permission mode on transfers to hosts


### Fixed

- **tests**: pre-init each worker's coverage schema to kill the `no such table: context` race
- **tests**: close hosts in the shell-history e2e fixture
- **monitor**: frontend UX triage (8 items) + hover-scoped y crosshair


## [0.7.3] - 2026-07-20

### Added

- **cov**: catch line-shifted clang stale deploys via function checksums
- **cov**: structural .gcda/.gcno stamp check before lcov capture
- **testbed**: basecamp LLEXT enablement — ext_svc helper, uart1 protocol serial, 32 KB+ sizing


### Documentation

- **cov**: extend the .gcno stamp guard to GCC and clang Unix builds
- **cov**: per-build-type coverage subpages (GCC/clang/embedded) + README feature mention


### Fixed

- **monitor**: keep the per-run access key out of the log files


### Maintenance

- **vagrant**: updated playground host definition for easier addressing
- **vagrant**: set playground VM's SSH forward port


## [0.7.2] - 2026-07-19

### Added

- **make**: browser lane defaults to 2 workers behind a cores+RAM gate
- **BREAKING** **make**: tier `make nox`, env-gate browser sharding, exclude stability from parallel runs (#plan 2026-07-18)
- **BREAKING** **monitor**: dashboard event marking + chart gesture rework (#spec 2026-07-18)
- **BREAKING** **monitor**: collapse CPU into one chart, drop per-PID tracking


### Dependencies

- **deps**: bump @fontsource-variable/inter from 5.2.8 to 5.3.0 in /web
- **deps-dev**: bump hypothesis from 6.156.6 to 6.157.0
- **deps**: bump the tailwindcss group in /web with 2 updates
- **deps-dev**: bump @vitest/coverage-v8 to 4.1.10 alongside vitest
- **deps-dev**: bump vitest from 4.1.9 to 4.1.10 in /web
- **deps-dev**: bump @biomejs/biome from 2.5.3 to 2.5.4 in /web
- **deps**: bump tailwindcss from 4.3.2 to 4.3.3 in /web
- **deps-dev**: bump nox from 2026.4.10 to 2026.7.11
- **deps**: bump typer from 0.26.8 to 0.27.0
- **deps-dev**: bump ty from 0.0.58 to 0.0.61
- **deps**: bump fastapi from 0.139.0 to 0.139.2
- **deps-dev**: bump vite from 8.1.4 to 8.1.5 in /web
- **deps-dev**: bump ruff from 0.15.21 to 0.15.22
- **deps**: bump actions/setup-node from 6.4.0 to 7.0.0


### Fixed

- **tests**: banner spec fed epoch-ms to pause_at, which takes seconds (#161)
- **monitor,web**: catchable startup failures, CI deflakes, palette Backspace, UI polish
- **monitor**: catchable server startup failures; deflake banner + port tests
- **types**: declare options helpers take a dataclass type
- **vagrant**: don't let the SDK toolchain probe abort a fresh provision


## [0.7.1] - 2026-07-18

### Added

- **BREAKING** **monitor-web**: Untitled UI command layer + topology landing view (#specs 2026-07-17)
- **vagrant**: add a lightweight playground VM for user-perspective otto testing
- **BREAKING** **cli**: otto init sample plumbing, full settings.toml, schemas area (#spec 2026-07-17)
- **BREAKING** **monitor**: gate the dashboard behind a per-run access key; optional TLS
- **tunnel**: stability suite (make stability-tunnel) + fix racing add_tunnel
- **BREAKING** **bed**: move the 192.168.1.x data plane to a dedicated eth2 NIC; tunnel stability suite spec + plan
- **BREAKING** **monitor**: render live tunnels as overlays in the topology view
- **cli**: show the banner only on help screens, never during execution (#140)


### Changed

- **BREAKING** **make**: Python↔TS quality/test parity (language-axis targets + merged TS coverage gate)


### Documentation

- post-merge follow-ups — host-schema refs to lab-config, complete seam digest
- **BREAKING** restructure the toctree by functional area; make architecture design-only


### Fixed

- **monitor**: stop the live-chart tooltip crashing mid-zoom (getRawIndex of undefined)
- **monitor**: open the --db session archive eagerly and atomically
- **cli**: lab-scope host-id tab completion everywhere, not just otto host
- **BREAKING** **tunnel**: docker never required or started at endpoints; Rich-table list; real 192.168.1.x data plane (#139)


### Maintenance

- post-merge follow-ups to the Makefile Python↔TS parity work


## [0.7.0] - 2026-07-15

### Added

- **BREAKING** **monitor**: lay the topology map out by the data plane, not the hop chain
- **BREAKING** **monitor**: close the 5b spec gaps; adopt Untitled UI as the shell's foundation
- **BREAKING** **lab**: combine labs with '+' instead of ','
- **BREAKING** **monitor**: live streaming into the session-shaped shell
- **monitor**: retire the fixture-stem enumeration; topology polish
- **monitor**: collapse the topology edge encoding and fix the link inspector
- **BREAKING** **monitor**: sessionized capture and a real format:1 producer
- **web**: explain the topology canvas and stop its edges from disappearing
- **web**: monitor topology — hop-layered map, link inspector, reachability cascade
- **BREAKING** **link**: port-scoped impairment — degrade one service's traffic per link
- **web**: monitor views — derived health, fleet grid, synced ECharts stack, events
- **BREAKING** **api**: post-extraction polish — Result naming, named errors, log ergonomics
- **BREAKING** **web**: review-first monitor shell — Import front door, hash routing, behavior-spec pivot
- **BREAKING** **api**: library-first suite/coverage/reservations + breaking renames
- **monitor**: versioned export format (format: 1) + committed dummy-data fixtures
- **link**: otto link impair/repair/list — netem impairment with endpoint & in-path placements
- **BREAKING** **tunnel**: otto tunnel CLI — bidirectional multi-hop socat tunnels + docker endpoints
- **BREAKING** **cov**: per-run coverage contexts — line-level run traceability
- **cov**: ignore whitespace-only changes in manual-coverage line remapping
- **link**: otto link CLI + live host-resident socat tunnels
- **BREAKING** **host**: derive host id from slugged element; lab-scoped logical index; display name
- **schema**: export lab.json object schema + link schema, retire hosts array schema
- **link**: async discovery contract and all_links reconciliation
- **link**: versioned owner-agnostic sentinel codec + discovery parser
- **link**: declared-link resolution, implicit hop derivation, Lab.static_links()
- **BREAKING** **lab**: hard cutover hosts.json -> lab.json object with hosts/links sections
- **link**: runtime Link/LinkEndpoint/Provenance with deterministic route ids
- **link**: LinkSpec/LinkEndpointSpec boundary models for lab.json links entries
- **host**: interfaces become netdev-keyed Interface objects with string shorthand


### Changed

- **BREAKING** **tunnel,link**: daemon toolkit + pluggable TunnelCarrier seam


### Dependencies

- **deps-dev**: bump ty to 0.0.58 and fix the diagnostics it adds
- **deps-dev**: bump @types/node from 26.1.0 to 26.1.1 in /web
- **deps-dev**: bump vite from 8.1.3 to 8.1.4 in /web
- **deps-dev**: bump hypothesis from 6.156.1 to 6.156.6
- **deps**: bump uvicorn from 0.50.0 to 0.51.0
- **deps-dev**: bump ruff from 0.15.20 to 0.15.21
- **deps-dev**: bump @biomejs/biome from 2.5.2 to 2.5.3 in /web
- **deps**: bump astral-sh/setup-uv from 8.3.0 to 8.3.2
- **deps-dev**: bump typescript from 6.0.3 to 7.0.2 in /web


### Documentation

- **spec**: port-scoped link impairment design
- **spec**: library extraction + breaking renames design
- lab.json cutover across living docs + otto.link API pages
- **plans**: link foundation implementation plan (sub-project #1)
- **plans**: planned out `otto link` feature


### Fixed

- **web**: format two live-streaming test files with Biome
- **monitor**: make the link inspector reserve space instead of overlaying the map
- **web**: make parallel same-column links independently clickable (#131)
- **test**: wait for React Flow's edges instead of snapshot-counting them (#130)
- **test**: evict side-effect origin modules in _isolate_registries (the other half of #108)
- **web**: topology zoom controls follow the app's dark theme
- **docs**: rewrite dashboard media capture for the review-first shell
- **BREAKING** **host**: daemons survive last-logout (linger) and telnet-term ps scans (\grep)
- **docs**: stub the dashboard media capture — the live page it photographs is gone
- **web**: exclude generated monitor fixtures from Biome
- **monitor**: re-abort late connections in force_stop so shutdown converges
- **docs**: exclude discover_dynamic_links_status from otto.link automodule
- **link**: lowercase protocol in link id, contain unrelated-lab link errors, harden doctor + tests
- **link**: harden cross-lab addressing build against malformed unrelated-lab host records
- **test**: isolate global registries, tmp imports, and otto.cli module identity across repeats


### Maintenance

- **vscode**: exclude worktrees from the file watcher and search
- **agents**: define worktree discipline
- increased dev VM RAM to 4 GB


## [0.6.0] - 2026-07-06

### Added

- **host**: login-proxy resync via confirm_live; retire interim knobs + lookbehind
- **host**: recover_session via confirm_live (echo-proof, fixes REPL false-positive)
- **host**: echo-proof exit-code recover probe on BashFrame; recover_pattern
- **host**: shared confirm_live shell-liveness loop
- **host**: per-session timeout override for app_shell() and attach()
- **host**: host.app_shell() context manager + public exports
- **host**: AppShell REPL abstraction with prompt-regex cmd() and session locking
- **host**: Parsed models with nested regex-region parsing
- **result**: ShellResult for AppShell commands
- **host**: login-proxy e2e on the mysql bed; public exports
- **host**: interact --as-user replays login-proxy hops over the bridge
- **host**: oneshot/nc route through proxied pool sessions when the user is proxied
- **host**: proxied logins at session establishment (default, named, pooled)
- **host**: switch_user/as_user route through the login-proxy engine; _perform_su deleted
- **BREAKING** **host**: migrate in-repo lab data + schemas to list-creds
- **BREAKING** **host**: creds become list[Cred]; ConnectionManager resolves the direct-auth chain
- **models**: CredSpec list-creds boundary validation
- **host**: perform_switch engine with recursive via-switching
- **host**: login-proxy registry, Cred, chain resolution, built-in su proxy
- **web**: EventTable — kind="table" tabs render log-event rows
- **web**: log-event data layer — store slice, SSE dispatch, /api/data hydration
- **BREAKING** **monitor**: TabSpec kind/columns — table tabs on the /api/meta wire
- **monitor**: RegexLogEventParser — named groups become table columns
- **monitor**: log-event persistence and wire — DB table, batched SSE, /api/data
- **monitor**: CsvMetricParser + timestamp high-water mark
- **monitor**: parse_tick contract — timed samples, log events, collector cutover
- **examples**: UptimeParser — executed custom-parser template + scoping integration test
- **monitor**: regex host patterns for register_host_parsers (fullmatch, loud ambiguity)
- **monitor**: enterprise net/fs OID contract + named SNMP bundles (otto-core/net/fs)
- **BREAKING** **monitor**: SNMP counter->rate + meta_of descriptors (process_snmp_values replaces points_from_values)
- **monitor**: parser-health warnings (edge-triggered failures + never-produced backstop)
- **monitor**: Swap series rides free -b in MemParser
- **monitor**: ProcCountParser — runnable/blocked/total process counts
- **monitor**: PerCoreCpuParser — busy%% per core from /proc/stat deltas
- **monitor**: DiskIoParser — per-device B/s from /proc/diskstats deltas
- **monitor**: SocketsParser — established/time-wait counts from ss -s
- **monitor**: NetDevParser — per-interface rx/tx rates on a Network tab
- **monitor**: shared counter->rate helpers + ParseContext.ts
- **cov**: otto cov report --prefix strips a display root from report paths
- **BREAKING** **cov**: report sorter served from the vite-built covreport bundle
- **web**: TypeScript port of the coverage-report sorter with Vitest pins
- **cov**: clang gcov support — stamp-based discovery + llvm-cov capture
- **BREAKING** **web**: React monitor dashboard replaces the vanilla-JS frontend
- **cli**: cov get defaults to the standard per-invocation output dir
- **cov**: persist per-file excluded_lines in store.json
- **cov**: expand ${sut_dir} in tier harvest_dirs on read
- **cov**: tier-colored rendering, legend, state rows, provenance table
- **cov**: reporter consumes captures, manual store, unit harvest; e2e pin guard
- **cli**: otto cov clean — zero remote .gcda counters
- **cli**: otto cov get — single retrieval command; test --cov emits captures
- **cov**: per-board capture.json production from fetched counters
- **cov**: line states + provenance in store; blob-anchored manual validity pass
- **cov**: manual capture store dir + exclusion-marker scan
- **cov**: Capture artifact model with dirty-tree remap and blob anchors
- **cov**: bidirectional hunk remap engine
- **cov**: git plumbing helpers for capture pinning
- **cov**: runtime TierConfig accessor for declarative tiers
- **cov**: typed [coverage] settings with declarative tiers, colors, exclusions
- **cli**: warm --tests completion with pytest-collected test names
- **cli**: tab completion for --lab and --tests
- **monitor**: MonitorServer.force_stop(); harness sheds its uvicorn reach-in
- **monitor**: project-level register_parsers() — extend/override defaults for all hosts
- **monitor**: per-parser collection intervals via per-bucket loops
- **BREAKING** **monitor**: parser API v2 — parse(output, *, ctx: ParseContext); no more parser mutation
- **monitor**: typed /api/meta contract (ChartSpec/TabSpec/MonitorMeta) + schema export
- **cli**: otto reservation is lab-free — whoami needs no lab, check loads it lazily
- **cli**: otto init epilogue — next steps + idempotent re-runs
- **cli**: otto init doctor mode — validate existing areas via real ingestion
- **cli**: otto init prompt/flag semantics — per-area confirms, --all, area flags
- **cli**: otto init — area scaffolds with inline templates
- **models**: allow _-prefixed annotation keys in hosts.json entries
- **test**: suite-less selection runs — --tests names and -m alone
- **suite**: default-construct suite Options per class in multi-suite runs
- **suite**: auto-register Test* OttoSuite subclasses; delete @register_suite
- **cov**: incremental product builds + helpful polluted-tree error, no tracebacks
- **cli**: third-party group subcommands tab-complete on the fast path
- **cli**: live Typer apps without help= inherit their own Typer-native help
- **cli**: unified command registry + bootstrap composition root; user-extensible top-level CLI
- **BREAKING** **result**: unify host-verb returns into the Result family
- **cli**: built-in local host + per-command output dirs; fix --help crash across groups
- **cli**: CLI-subprocess e2e coverage + hostless marker + 3 surfaced fixes
- **BREAKING** **host**: remove the repeat-command scheduler (RepeatRunner)


### Changed

- **host**: fold session handshake onto confirm_live
- **host**: give bash recover its own distinct digit marker (drop drain)
- **monitor**: extract history import/export; acknowledge new modules in import budget
- **monitor**: extract MetricStore from MetricCollector
- **monitor**: extract MetricDB from MetricCollector
- **monitor**: extract Broadcaster from MetricCollector
- remove 'from __future__ import annotations' across src (repo ban)


### Dependencies

- **deps-dev**: bump @types/node from 24.13.2 to 26.1.0 in /web
- **deps**: bump plotly.js-gl2d-dist-min from 3.6.0 to 3.7.0 in /web
- **deps**: bump astral-sh/setup-uv from 8.2.0 to 8.3.0
- **deps**: bump typing-extensions from 4.15.0 to 4.16.0
- **deps**: bump fastapi from 0.138.1 to 0.139.0
- **deps**: bump asyncssh from 2.23.1 to 2.24.0
- **deps-dev**: bump ty from 0.0.55 to 0.0.56
- **deps-dev**: bump hypothesis from 6.155.7 to 6.156.1
- **deps**: bump uvicorn from 0.49.0 to 0.50.0
- **deps**: raise ruff floor to 0.15.20, the currently-locked version


### Documentation

- **todo**: add e2e embedded REPL-product harness to the embedded-recovery follow-up
- **todo**: tee up fresh-worktree web-dist build gap (make coverage Error 127)
- **todo**: queue embedded-recovery tests; mark echo-proof I-3 fix implemented
- **monitor**: design spec for Untitled UI + ECharts redesign
- **web**: frontend redesign plan
- **todo**: tee up TS-tooling follow-ups
- **contributing**: document the web/ TypeScript quality gates
- **todo**: track echo-proof recover_session follow-up + deferred AppShell review minors
- **host**: note attach() session-discard caveat after app-shell timeout
- AppShell cookbook, login-proxy extending guide, list-creds host-database guide
- **plan**: update login-proxy and app shell plan
- **todo**: monitor Phase 3 Plan B ship-as-noted follow-ups
- **monitor**: log-sourced data guide — CSV digests, syslog event tables, large files
- **monitor**: Plan B implementation plan — log-sourced data
- **todo**: monitor Phase 3 Plan A ship-as-noted follow-ups
- **monitor**: Phase 3 metrics — Unix parser tables, OID contract, bundles, warnings
- **monitor**: edge-triggered parser-health warnings + Plan A implementation plan
- **monitor**: Phase 3 metrics-expansion design spec
- **cov**: build-time screenshot of the coverage report in the guide
- **tests**: restore browser-guard rationale dropped in the extraction
- **cov**: align guide/reference/architecture with the shipped pipeline
- **plan**: record deferred lcov-rc wiring for custom exclusion markers
- **cov**: custom markers are render-only; provenance table is manual-only; filename pattern
- **cov**: declarative tiers, otto cov get/clean, manual captures, validity semantics
- **todo**: spec the collected-tests completion cache follow-up
- showcase --lab / --tests completion, document the static-scan boundary
- **architecture**: rename "pillars" to "first-party commands"
- **monitor**: API pages for the decomposed modules; ctx/interval/register_parsers guide
- **monitor**: note dormant orphaned-bucket risk at the gather site
- **plans**: save plans and specs for command revamps
- **architecture**: restructure as a story — pillars, lifecycle tree, subsystems, utilities
- onboarding rewritten around otto init; underscore-key idiom documented
- **test**: selection-run syntax, discovery-scope tests key, decorator-less suites
- **specs**: otto init scaffolding + pytest-native flexibility designs and plans
- accuracy sweep across all pages + new architecture tree
- **spec**: selection-based otto test — listing + running by suite/marker/test
- **spec**: test/suite listing rework — registry-based --list-suites + hardened collect_tests
- make @options the standard options decorator


### Fixed

- **test**: reap orphaned uvicorn transports in dashboard harness teardown
- **make**: retry npm ci in web-install only on network-class failures
- **host**: fail-fast on dead session in send/expect; collect long-dead session tests
- **host**: harden login-proxy resync against the tty-flush window
- **test**: give monitor scoping e2e an adequate per-tick timeout budget
- **make**: auto-build web dist for coverage/dashboard on fresh checkouts
- **monitor**: close listening sockets before aborting in force_stop
- **make**: npm-ci web/ deps at the start of release/all/ci
- **test**: isolate the SUITES registry per suite test; guard it in CI
- **monitor**: prime the SSE stream so Firefox reaches "live" at once
- **host**: mark session for recovery when app-shell launch times out
- **host**: parse type-conversion failures return a failed ShellResult; reject non-Parsed list fields
- **host**: line-anchor login-proxy resync marker so it is sound on echo-on bridges
- **host**: resync shell after login-proxy transitions to survive su/sudo tty flush
- **host**: consume matched bytes in _BridgeProxyIO.expect so multi-hop replay waits per hop
- **host**: symmetric full via-cred lookup at session-establishment proxy
- **host**: wrap all login-proxy failures in LoginProxyError
- **vagrant**: retry west update to survive transient module-fetch resets
- **monitor**: provisional-tail guard — confirm the final line across reads
- **monitor**: final-review fixes — log-only hosts, torn-line guard, year rollover
- **monitor**: final-gate fixes — ruff format drift, ty-narrowed table columns
- **monitor**: export/json key-set pin missed log_events
- **monitor**: inject year before strptime for year-less timestamp formats
- **docs**: wire up otto.monitor.rates API page; fix two docstring gates
- **monitor**: explicit params in net-descriptor helper (ty gate)
- **monitor**: failed ticks still parse and record points; only health bookkeeping is success-gated
- **monitor**: silent-parser backstop counts only succeeding ticks; no literal None in failure msg
- **completion**: scope `otto host <TAB>` to the selected lab
- **test**: dashboard dist-guard matcher mirrors the browser tests' full marker set
- **test**: hermetic OTTO_* env — ambient sut_dirs broke the bootstrap test
- **cov**: anchor blobs cwd-relative — nested sut_dir produced empty captures
- **test**: otto test --cov-report renders via the collection model
- **cov**: scope `get --clean` to unix hosts; robust report errors
- **cov**: remap dirty-tree e2e captures HEAD→worktree at report time
- **cov**: resolve relative harvest_dirs against the repo root
- **cov**: clean one-line errors for all new failure modes
- **cov**: exclusion display is render-time; thread extra_markers reporter→renderer
- **cli**: cov clean scopes its sweep to the computed unix hosts
- **cli**: test --cov capture tail never fails the run; cover the tail with tests
- **cov**: preserve never-reached branch state through capture format
- **cov**: position-aware START/STOP handling in exclusion scan
- **cov**: skip unanchored sources (no HEAD blob) in build_capture
- **cov**: gitio raises on non-repo paths; cat_blob routed through _run
- **cli**: user-facing help for the otto test group
- **monitor**: concurrent tick cadence restored; project parsers reach historical catalog; pin gaps closed
- **monitor**: historical collectors declare the parser catalog — --file mode renders again
- **monitor**: release the flock fd when MetricDB.open() fails mid-way
- **test**: add dashboard browser coverage; playwright-proof pytester inner runs; provision chromium libs
- **test**: selection runs skip non-matching repos, per-repo --results, loud --tests+suite conflict
- **cli**: otto init lab doctor rejects non-object hosts.json entries cleanly
- **cli**: otto init epilogue honors comma-or-pathsep OTTO_SUT_DIRS convention
- **cli**: otto init derives area names from existing settings.toml, not the dir name
- **suite**: narrow cls before use in suite_options; docstring + comment polish
- **test**: cut conftest loading at the repo root, not the suite dir
- **firmware**: backport Zephyr fs-shell mount-leak fix for 2.7 and 3.7 beds
- **host**: probe mount state with statvfs instead of leaking Zephyr re-mounts
- **test**: park repo1 suites by source FILE, not origin prefix
- **host**: built-in local host is not fleet — all_hosts/do_for_all_hosts exclude it
- **test**: close the sys.modules isolation gap; fix embedded-cov e2e Result drift
- **cli**: --show-lab/--list-hosts fail loud on contained bootstrap errors
- **cli**: completion resolves real commands by dispatch target only, not COMP_WORDS sniffing
- **cli**: contain phase-1 config-data errors; otto --help survives malformed settings.toml
- **test**: list otto-test suites from the registry; harden collect_tests; add --list-tests/--list-markers


### Maintenance

- **todo**: remove login proxy and app shell as todo items
- **todo**: add frontend component framework update to todo list
- **sql**: update vagrant config to install MySQL on unix hosts
- **todo**: tweaked ideas around application shells
- **todo**: added more future ideas to todo list
- **plans**: save plans for future work
- **todo**: added future work items
- **todo**: mark termynal docs item done
- **todo**: prune stale files; re-verify fable ranked list against main
- **todo**: update todo list
- **cli**: hygiene batch from the registry-unification final review
- **githook**: update Claude model names
- **todo**: updated review by fable


## [0.5.4] - 2026-06-30

### Added

- **logger**: three-sink logging with per-command LogMode + library capture


### Changed

- **host**: finish LogMode API — pure LogMode + session.log transcript
- **otto**: make `import otto` import-light via PEP 562 lazy exports (Part D)
- trim otto startup imports + add deterministic import-budget guard
- **lint**: clear PGH003 + empty the ratchet (strict-linting phase S)
- **lint**: docstring formatting + deny D105/D107 (strict-linting phase D-1)
- **lint**: annotate src/scripts (strict-linting phase A)
- **lint**: clear cleanup-straggler ratchet debt (strict-linting phase 4b)
- **lint**: clear naming & bug-class ratchet debt (strict-linting phase 4)
- **lint**: clear UP/RUF/PERF ratchet debt (strict-linting phase 3)


### Documentation

- **cli,scripts**: docstrings for app layer + clear D ratchet (strict-linting phase D-4)
- **models,coverage,configmodule**: docstrings for the data/config layer (strict-linting phase D-3)
- **host**: docstrings for the public Host API (strict-linting phase D-2)
- **lint**: add more linting plans
- **lint**: linting design
- **logger**: three-sink logging design spec
- **lint**: add plans for stricter linting and formatting


### Fixed

- **import-budget**: gate on non-stdlib module count, not raw sys.modules (#88)
- **configmodule**: define get_completion_names before apply_repo_settings (circular import)
- **lint**: adopt bugbear/comprehension/simplify — B,C4,SIM,PIE (Phase 2)


### Maintenance

- **todo**: update todo items
- **lint**: clean up ruff ignore list
- **todo**: update todo list items
- **lint**: adopt ruff format @100 + strict select=ALL ratchet + wire gate (Phase 0+1)


## [0.5.3] - 2026-06-28

### Added

- **host**: kernel-module load/unload/lsmod + per-class CLI parsers
- **host**: per-session current_user tracking & elevation (Spec A)
- **nfs**: NFS-readiness — monitor DB journal adapt + time-boxed log rotation


### Changed

- **BREAKING** **logger**: make 'otto' a plain logging.Logger


### Dependencies

- **deps**: bump telnetlib3 from 4.0.4 to 4.0.5
- **deps-dev**: bump bump-my-version from 1.3.0 to 1.4.1
- **deps**: bump actions/checkout from 6.0.3 to 7.0.0
- **deps**: bump pydantic-settings from 2.14.0 to 2.14.2
- **deps**: bump pydantic from 2.12.5 to 2.13.4
- **deps-dev**: bump ty from 0.0.54 to 0.0.55
- **deps**: bump starlette from 0.52.1 to 1.3.1
- **deps**: bump typer from 0.26.7 to 0.26.8
- **deps-dev**: bump hypothesis from 6.155.2 to 6.155.7
- **deps**: bump sse-starlette from 3.4.4 to 3.4.5
- **deps**: bump fastapi from 0.136.3 to 0.138.1


### Documentation

- save forgotten plans and todo files
- **release**: drop manual-publish make targets; scrub publishing docs
- drop stale version string from docs title
- **logger**: implementation plan for standard-logging refactor
- **logger**: spec for standard-logging refactor (subclass removal + output_dir→OttoContext); split out import-light __init__


### Fixed

- **logger**: migrate repo1 sample instructions off logger.output_dir
- **host**: tolerate child exiting mid-scan in LocalSession recovery


## [0.5.2] - 2026-06-26

### Added

- **testing**: backend conformance suite + sample reference backends
- **storage**: make the host source a registered, pluggable backend
- **reservations**: modernize interface — multi-holder who_reserved, named-registry backends, -R break-glass, cached --as-user completion


### Dependencies

- **deps**: bump pytest to 9.1.1 and fix show_test_item() call
- **deps-dev**: bump ruff from 0.15.17 to 0.15.20
- **deps-dev**: bump ty from 0.0.49 to 0.0.54


### Documentation

- host-database guide, reservations upgrade, team-setup onboarding
- enable Sphinx nitpicky with zero ignores


## [0.5.1] - 2026-06-25

### Added

- **cli**: converge run/put/get/login onto @cli_exposed


### Changed

- **tests**: speed up the suite — host-pool lease, front-load, docker pooling
- **tests**: restructure into unit/integration/e2e tiers + dedup (fable #5)
- **cli**: skip host build during otto-host verb completion


### Documentation

- harden doctest coverage — execute examples, add gates, drop the +SKIP charade
- **tests**: test-suite speedup design + plan + baseline (fable follow-up)
- **tests**: spec + plan for test-suite restructure & dedup (fable #5)


### Fixed

- **build**: put venv on PATH for release-flow tools in Makefile
- **tests**: re-group docker-e2e CLI tests to avoid coverage schema-init race


### Maintenance

- **lab**: docker on all three Unix test VMs + DRY their definitions


## [0.5.0] - 2026-06-22

### Added

- **cli**: auto-expose host methods as class-scoped `otto host` subcommands
- **host**: converge product defaulting into one [host_preferences] block
- **host**: switch term/transfer via the override seam; drop in-place setters
- **host**: term families + product host_preferences capability resolution
- **host**: lab-declared term/transfer menus with resolved active selection
- **host**: register products via code providers at host ingest
- **host**: add posix remote file operations (PosixFileOps mixin) + embedded subset
- **host**: add power control, reboot/shutdown & reachability waits to hosts
- **host**: add privilege elevation (sudo, su, as_user) to hosts
- **host**: add dependency-injected product lifecycle to hosts


### Changed

- **host**: defer asyncssh/aioftp/telnetlib3 to point-of-use
- **models**: drop products from HostSpec — it's repo-logic, not lab data


### Dependencies

- **deps**: declare starlette as an explicit dependency
- **deps**: bump uvicorn from 0.48.0 to 0.49.0


### Documentation

- **host**: restructure otto host guide into a nested Hosts group; refresh currency
- **deps**: list starlette in the dependency table
- **todo**: added minor cleanup tasks
- **host**: capability-resolution spec + host-preferences end-state backlog
- **host**: add product-providers design spec


### Fixed

- **host**: render element_id as its number in host id/name


## [0.4.5] - 2026-06-19

### Added

- **suite**: @options decorator + first-class pydantic Options validation
- **cli**: support Typer 0.26 — re-home runner options via public Context injection


### Changed

- **host**: split transfer.py into a per-backend transfer/ package
- **models**: collapse pure-data forward types into frozen pydantic dataclasses


### Fixed

- **scripts**: qemu-restart selects embedded guests by creds shape, not os_type


## [0.4.4] - 2026-06-18

### Added

- **host**: registry public API for term/transfer backends (WS#4)


## [0.4.3] - 2026-06-17

### Added

- **schema**: otto schema export — JSON Schema for hosts.json / settings.toml / reservations
- **models**: pydantic monitor records — MetricPoint + import/export rows + frozen SnmpMetric
- **models**: pydantic settings boundary — SettingsModel + docker/os-profile/reservation specs + OttoEnvSettings (Phase A plan 3)
- **models**: integrate host specs — registry carries spec, factory collapse, command_frame, interfaces (Phase A 2b)
- **models**: host spec models (HostSpec/Unix/EmbeddedHostSpec) — Phase A plan 2a
- **models**: pydantic boundary layer + option two-type split (Phase A, plan 1)


### Changed

- **BREAKING** **naming**: snake_case sweep — element vocab, os_* fields, host filenames, API


### Documentation

- list pydantic + pydantic-settings in getting-started dep table


### Fixed

- **docs**: extend RST title underlines broken by the WS#2 rename


### Maintenance

- **plans**: record plan progress
- **plans**: registry factory integration
- **plans**: save some plans
- **plans**: saving claude's plans


## [0.4.2] - 2026-06-14

### Added

- **context**: explicit OttoContext runtime + deterministic host lifecycle


### Dependencies

- **deps-dev**: bump ruff from 0.15.16 to 0.15.17
- **deps-dev**: bump ty from 0.0.45 to 0.0.49
- **deps**: bump asyncssh from 2.23.0 to 2.23.1


### Documentation

- **guide**: add library-usage to user-guide toctree


### Fixed

- **test**: stop nightly stability flake — uncharge the 2s retry backoff from tight test budgets


### Maintenance

- **tasks**: save specs and designs


## [0.4.1] - 2026-06-13

### Added

- **host**: add embedded load()/unload() binary-load API + BinaryLoader strategy
- **host**: add per-command log=False to hide noisy commands from logs
- **host**: log buffered-frame output via parse_output, not the raw stream


### Documentation

- **todo**: Review feedback of otto's design


### Fixed

- **host**: satisfy ty — cast resolved ShellCommand.log to bool


## [0.4.0] - 2026-06-12

### Added

- **BREAKING** **host**: OS-agnostic EmbeddedHost + host-class registry (ZephyrHost)
- **embedded**: Zephyr embedded-host support + test-suite stability hardening (#52)


### Changed

- **test**: drop local loop-cleanup guards now covered by the reaper


### Dependencies

- **deps-dev**: bump ty from 0.0.39 to 0.0.45
- **deps-dev**: bump ruff from 0.15.14 to 0.15.16
- **deps**: bump astral-sh/setup-uv from 8.1.0 to 8.2.0
- **deps**: bump fastapi from 0.136.1 to 0.136.3
- **deps-dev**: bump hypothesis from 6.152.9 to 6.155.2
- **deps**: bump actions/checkout from 6.0.2 to 6.0.3
- **deps**: bump uvicorn from 0.47.0 to 0.48.0
- **deps**: bump telnetlib3 from 4.0.3 to 4.0.4 (#44)


### Documentation

- **embedded**: repoint orphaned :doc: ref after relocating the FS how-to
- **embedded**: relocate embedded-extension how-tos into the guide; drop stale API pages
- add embedded/lab-config/os-profile guides
- **host**: plan generic EmbeddedHost + host-class registry
- **make**: group `make help` with nox/coverage/stability-{unit,unix,embedded} shorthand


### Fixed

- **lab-health**: route host probes by credential shape, not osType literal
- **docker**: poll for the container id after a successful compose up
- **docker**: retry compose up once past the libnetwork "network not found" race
- **embedded**: force LLEXT link tail to track the recompiled object
- **types**: satisfy ty 0.0.45's new lint rules
- **host**: never create an event loop in RemoteHost.__del__
- **cli**: make --xdir optional again, defaulting to CWD
- **test**: don't let the loop reaper close wider-scoped pytest-asyncio loops
- **test**: reap orphaned pytest-asyncio loops to kill misattributed CI flake


### Maintenance

- **submodule**: ignore embedded-gcov worktree churn


## [0.3.6] - 2026-05-24

### Dependencies

- **deps-dev**: bump ty from 0.0.37 to 0.0.39 (#34)
- **deps**: bump telnetlib3 from 4.0.2 to 4.0.3 (#35)
- **deps-dev**: bump ruff from 0.15.13 to 0.15.14 (#36)
- **deps-dev**: bump hypothesis from 6.152.7 to 6.152.9 (#33)
- **deps**: bump peter-evans/create-issue-from-file from 5 to 6 (#32)


### Fixed

- **configmodule**: close inner pytest.main()'s leaked event loop in collectTests
- **cli**: require --xdir and harden removeOldLogs against foreign trees


## [0.3.5] - 2026-05-19

### Added

- **telnet**: speed up telnet connect by removing the login drain


### Changed

- **transfer**: retire the dedicated nc monitor session


### Documentation

- add release runbook and PyPI install instructions


### Fixed

- **host**: stop close() from running a process-wide gc.collect()
- **transfer**: reap orphaned nc listener on cancelled transfer


## [0.3.4] - 2026-05-17

### Added

- **docker**: auto-start container stack on access when not running
- **configmodule**: exclude Docker containers from the fleet host generator
- **logger**: print output dir on exit; clean logs only on subcommands


### Dependencies

- **deps-dev**: bump ruff from 0.15.12 to 0.15.13 (#31)
- **deps**: bump uvicorn from 0.46.0 to 0.47.0 (#26)
- **deps-dev**: bump hypothesis from 6.152.4 to 6.152.7 (#27)
- **deps-dev**: bump nox-uv from 0.7.1 to 0.8.0 (#28)
- **deps**: bump sse-starlette from 3.4.2 to 3.4.4 (#30)
- **deps-dev**: bump ty from 0.0.34 to 0.0.37 (#29)


### Documentation

- true up CLI/API docs and add a dependency-table sync check


### Fixed

- **transfer**: serialize nc-get size prefetch on the monitor session
- **host**: connect oneshot pool sessions concurrently, not serially
- **host**: raise on undefined hop host ID
- **logger**: render console output at the true terminal width


## [0.3.3] - 2026-05-15

### Added

- **host**: bound nc listener wait to prevent infinite transfer hangs


### Fixed

- **host**: serialize ConnectionManager lazy-init to stop transport leaks
- **host**: clean up half-built telnet connections on cancellation
- **host**: recheck cached TelnetClient liveness in ConnectionManager
- **host**: serialize FTP transfers on the shared aioftp client
- **host**: recover ShellSession after external cancellation
- **host**: serialize SessionManager get-or-create paths


### Maintenance

- **todo**: add migration plan
- **todo**: Updated todo list
- **makefile**: Cleanup up Makefile help strings


## [0.3.1] - 2026-05-09

### Added

- Added docker container library and CLI support


### Dependencies

- **deps**: bump sse-starlette from 3.4.1 to 3.4.2 (#25)
- **deps**: bump asyncssh from 2.22.0 to 2.23.0 (#24)


### Documentation

- add python version support badges
- clarified that the `asyncio.run()` method is being used to call `Host.run()`
- added docker documentation to the doc tree


### Fixed

- **docker**: filter repos by default_host, not `--on`, for lab applicability
- fixed some type annotation errors


## [0.2.1] - 2026-05-05

### Added

- nox matrix on Python 3.10-3.14, OIDC release workflows (#12)
- add event monitoring to test suites
- add iteration banners
- add suite-level monitoring
- Added repo-wide and per-invocation host options


### Dependencies

- **deps**: bump sse-starlette from 3.3.3 to 3.4.1 (#18)
- **deps-dev**: update uv-build requirement from <0.11.0 to <0.12.0 (#17)
- **deps-dev**: bump ruff from 0.14.7 to 0.15.12 (#16)
- **deps-dev**: bump ty from 0.0.31 to 0.0.34 (#15)
- **deps**: bump actions/upload-artifact from 4 to 7 (#14)
- **deps**: bump actions/download-artifact from 4 to 8 (#13)
- **deps**: bump fastapi from 0.135.2 to 0.136.1 (#11)
- **deps**: bump telnetlib3 from 4.0.1 to 4.0.2 (#8)
- **deps**: bump uvicorn from 0.42.0 to 0.46.0 (#7)
- **deps-dev**: bump pytest-cov from 7.0.0 to 7.1.0 (#5)
- **deps**: bump typer from 0.24.1 to 0.25.1 (#19)
- **deps**: bump rich from 14.3.3 to 15.0.0 (#9)
- **deps-dev**: bump py-spy from 0.4.1 to 0.4.2 (#6)
- **deps**: bump tomli from 2.4.0 to 2.4.1 (#4)
- **deps**: bump pytest from 9.0.1 to 9.0.3 (#3)


### Documentation

- add host options to docs


### Maintenance

- Updated checkout and setup-uv github action versions (#20)
- Added plan for defining host default options
- Added official publish make target


## [0.1.0] - 2026-04-28

### Maintenance

- Added a `publish-test` makefile target


## [0.0.2] - 2026-04-28

### Fixed

- fix pytest requirement vs dev dependency


### Maintenance

- Added to the existing commit hook to prompt for commit type
- fixed release build versioning


## [0.0.1] - 2026-04-26

### Maintenance

- Made release target more verbose
- added GitHub templates
- set up release management

[Unreleased]: https://github.com/ludachrish3/otto-sh/compare/v0.23.0...HEAD
[0.23.0]: https://github.com/ludachrish3/otto-sh/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/ludachrish3/otto-sh/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/ludachrish3/otto-sh/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/ludachrish3/otto-sh/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/ludachrish3/otto-sh/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/ludachrish3/otto-sh/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/ludachrish3/otto-sh/compare/v0.16.1...v0.17.0
[0.16.1]: https://github.com/ludachrish3/otto-sh/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/ludachrish3/otto-sh/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/ludachrish3/otto-sh/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/ludachrish3/otto-sh/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/ludachrish3/otto-sh/compare/v0.12.2...v0.13.0
[0.12.2]: https://github.com/ludachrish3/otto-sh/compare/v0.12.1...v0.12.2
[0.12.1]: https://github.com/ludachrish3/otto-sh/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/ludachrish3/otto-sh/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/ludachrish3/otto-sh/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/ludachrish3/otto-sh/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/ludachrish3/otto-sh/compare/v0.8.8...v0.9.0
[0.8.8]: https://github.com/ludachrish3/otto-sh/compare/v0.8.7...v0.8.8
[0.8.7]: https://github.com/ludachrish3/otto-sh/compare/v0.8.6...v0.8.7
[0.8.6]: https://github.com/ludachrish3/otto-sh/compare/v0.8.5...v0.8.6
[0.8.5]: https://github.com/ludachrish3/otto-sh/compare/v0.8.4...v0.8.5
[0.8.4]: https://github.com/ludachrish3/otto-sh/compare/v0.8.3...v0.8.4
[0.8.3]: https://github.com/ludachrish3/otto-sh/compare/v0.8.2...v0.8.3
[0.8.2]: https://github.com/ludachrish3/otto-sh/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/ludachrish3/otto-sh/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/ludachrish3/otto-sh/compare/v0.7.4...v0.8.0
[0.7.4]: https://github.com/ludachrish3/otto-sh/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/ludachrish3/otto-sh/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/ludachrish3/otto-sh/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/ludachrish3/otto-sh/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/ludachrish3/otto-sh/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/ludachrish3/otto-sh/compare/v0.5.4...v0.6.0
[0.5.4]: https://github.com/ludachrish3/otto-sh/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/ludachrish3/otto-sh/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/ludachrish3/otto-sh/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/ludachrish3/otto-sh/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/ludachrish3/otto-sh/compare/v0.4.5...v0.5.0
[0.4.5]: https://github.com/ludachrish3/otto-sh/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/ludachrish3/otto-sh/compare/v0.4.3...v0.4.4
[0.4.3]: https://github.com/ludachrish3/otto-sh/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/ludachrish3/otto-sh/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/ludachrish3/otto-sh/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/ludachrish3/otto-sh/compare/v0.3.6...v0.4.0
[0.3.6]: https://github.com/ludachrish3/otto-sh/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/ludachrish3/otto-sh/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/ludachrish3/otto-sh/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/ludachrish3/otto-sh/compare/v0.3.2...v0.3.3
[0.3.1]: https://github.com/ludachrish3/otto-sh/compare/v0.2.1...v0.3.1
[0.2.1]: https://github.com/ludachrish3/otto-sh/compare/v0.1.0...v0.2.1
[0.1.0]: https://github.com/ludachrish3/otto-sh/compare/v0.0.2...v0.1.0
[0.0.2]: https://github.com/ludachrish3/otto-sh/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/ludachrish3/otto-sh/releases/tag/v0.0.1

