# I want to…

This page indexes the docs by goal: find the task you have in mind, and each
line links to the one place that answers it.

## Get started

- install otto — [Quick install](installation.md#quick-install)
- get TAB completion for otto's commands — {ref}`Enabling tab completion <enabling-tab-completion>`
- pin otto as a dependency of my project — [Recommended: manage otto as a project dependency](installation.md#recommended-manage-otto-as-a-project-dependency)
- install otto on a machine with no internet access — [Air-gapped installation](installation.md#air-gapped-installation)
- start a new project from scratch — [Scaffold](setup/shared-setup.md#scaffold)
- see what goes in a project's settings file — [The settings file](configuration/settings.md#the-settings-file)
- tell otto where my project is — [Projects, project roots and OTTOPATH](overview.md#projects-project-roots-and-ottopath)
- say which labs my project is for, and when I have to — {ref}`Project scope <project-scope>`
- run my first command on a host — {ref}`First success <shared-setup-first-success>`
- follow a worked example for command-line tools — {doc}`setup/tracks/shell`
- follow a worked example for a kernel module — {doc}`setup/tracks/kmod`
- follow a worked example for a Zephyr board — {doc}`setup/tracks/embedded`
- follow a worked example for tools in containers — {doc}`setup/tracks/docker`
- start working in a project someone else set up — {doc}`use/joining`
- help an AI coding agent write otto code — {doc}`setup/ai-agents`
- give several projects one Python environment — [Multi-project workspaces](installation.md#multi-project-workspaces)
- build my project's Python environment — {doc}`cli/env/index`
- find where a run wrote its output — [Output directories](cli/output-directories.md)
- set otto up for my whole team — {ref}`Setting up otto for a team <team-setup-checklist>`
- move my machines' facts out of lab files, into a JSON inventory or NetBox — {doc}`configuration/adopting-an-inventory`
- look up a word these docs use, such as "declared product" or "fleet" — {doc}`glossary`

## Describe my lab

- write a minimal lab file — [A minimal lab](configuration/lab-config.md#a-minimal-lab)
- describe many hosts that are set up the same way — {ref}`When hosts share a shape <lab-config-shared-shape>`
- split a lab across several files — [Splitting a lab across files](configuration/lab/files-and-membership.md#splitting-a-lab-across-files)
- use two labs in one run — {ref}`Combining labs with + <combining-labs>`
- see what a lab holds — [Inspecting what a lab holds](cli/selecting-a-lab.md#inspecting-what-a-lab-holds)
- see how otto reaches each host of a lab — {ref}`otto lab show --graph <lab-show-graph>`
- see one host's address and transports — {ref}`Describing one host <host-describe>`
- find out where a host's setting came from — {ref}`Where a host's values come from <precedence>`
- connect over SSH, telnet or a serial console — {ref}`Connection options <connection-options>`
- give many hosts the same connection settings — {ref}`Product host preferences <host-preferences>`
- reach a host through a jump host — [Reaching hosts through hops](cli/host/connections.md#reaching-hosts-through-hops)
- make commands on a telnet host behind a jump host faster — {ref}`Faster commands through a hop <telnet-through-a-hop>`
- store the passwords and keys otto logs in with — [Credentials and login proxies](configuration/host-sources.md#credentials-and-login-proxies)
- limit which hosts my project may touch — {ref}`Which hosts a run may target <project-scope-hosts>`
- check my lab files for mistakes — [The lab doctor](cli/init.md#the-lab-doctor)

## Install my products

- tell otto what to install — [A product](setup/defining-products-and-tools.md#a-product)
- decide whether a change goes on the product or in the install action — {ref}`Which do I change? <which-do-i-change>`
- install a tool such as a debugger beside my product — [A dev tool](setup/defining-products-and-tools.md#a-dev-tool)
- install a different build or command on some hosts — {ref}`Several products, several hosts <several-products>`
- run an extra install step that needs a value from each host — [When a command string is not enough](setup/defining-products-and-tools.md#when-a-command-string-is-not-enough)
- install the field build instead of the debug build — {ref}`Variants <product-variants>`
- declare many similar products (one per board, build or version) without repeating them — {ref}`Example: every board, in three builds <declared-worked-example>`
- declare products on a machine with no Jsonnet binding — {ref}`The list files <declared-list-files>`
- move `[[products]]` and `[[dev_tools]]` out of `settings.toml` — {ref}`init-migrate-declared`
- see which product lands on which host — {ref}`Inspecting products and dev tools <list-products-flag>`
- install everything on the lab with one command — [Zero effort: one project, one command](cli/run/defaults.md#zero-effort-one-project-one-command)
- finish an install that stopped partway — {ref}`--recover-partial <recover-partial>`
- add my own flag to `otto run install` — [A flag of your own](setup/customizing-project-instructions.md#a-flag-of-your-own)
- change what `install` does for my project — [Changing what the action does](setup/customizing-project-instructions.md#changing-what-the-action-does)
- check what is installed where — [Reading status](cli/run/defaults.md#reading-status)
- collect my products' logs from every host — [Where the logs land](cli/run/defaults.md#where-the-logs-land)
- take everything off the lab — {ref}`Taking a lab down <teardown-recipe>`
- preview a command without touching any host — [The default: validate, print, stop](cli/dry-run.md#the-default-validate-print-stop)

## Run commands on hosts

- run one command on a host from my shell — {doc}`cli/host/exec`
- run a command as root — [Elevating](cli/host/exec.md#elevating)
- run a command as another user — [Running as another user](cli/host/exec.md#running-as-another-user)
- copy a file to a host — {doc}`cli/host/put`
- copy a file from a host — {doc}`cli/host/get`
- open an interactive shell on a host — {doc}`cli/host/login`
- reboot a host — [`reboot` options](cli/host/capabilities/power.md#reboot-options)
- add a command of my own under `otto run` — {doc}`setup/running-instructions`
- act on every host in a group from Python — [Acting on a group at once](setup/selecting-hosts.md#acting-on-a-group-at-once)
- add delay or packet loss to a link — {doc}`cli/link/impair`
- make one host's network slow, without a link — {doc}`cli/host/capabilities/impairments`
- make one container's network slow — [Impair a container](cli/host/capabilities/impairments.md#impair-a-container)
- see what otto impairs on one host — {doc}`cli/host/capabilities/impairments`
- slow a network down only while a test runs — [Run a test under a bad network](setup/test-recipes.md#run-a-test-under-a-bad-network)
- forward a port to or through a host — {doc}`cli/tunnel/index`
- know what is still running on a host after otto was interrupted or my connection dropped — {ref}`when-otto-is-stopped`

## Write and run tests

- run my project's tests — [Running tests](cli/test/index.md#running-tests)
- run only some tests, by name or marker — {doc}`cli/test/selection`
- repeat a test to chase an intermittent failure — [Repeating a test](cli/test/index.md#repeating-a-test)
- move over from plain pytest — [Coming from pytest](cli/test/index.md#coming-from-pytest)
- write my first test — [A test](setup/running-tests.md#a-test)
- make sure products are installed before a test runs — [Declaring lab state: the ensure marker](setup/test-reference.md#declaring-lab-state-the-ensure-marker)
- give my tests command-line flags — [Flags for your tests](setup/running-tests.md#flags-for-your-tests)
- check every host in a group in one test — [Check every host in a group](setup/test-recipes.md#check-every-host-in-a-group)
- keep a test going after a failed check — [Non-fatal assertions with expect](setup/test-recipes.md#non-fatal-assertions-with-expect)
- keep one connection open across tests — {doc}`setup/host-scopes`
- find a test run's logs and results — [Where a run's files go](cli/test/index.md#where-a-runs-files-go)
- list the tests my project has — [Listing tests](cli/test/index.md#listing-tests)

## Collect coverage

- collect coverage from my product — {doc}`setup/coverage`
- build my product for coverage — [Instrument the build](setup/coverage.md#instrument-the-build)
- turn coverage on or off for a run — {ref}`Auto, on, off <coverage-tristate>`
- get an HTML coverage report — {doc}`cli/cov/report`
- report manual, e2e and unit coverage together — {doc}`cli/cov/three-tiers`
- zero or collect coverage from a daemon or a container's long-running process — {doc}`cli/cov/long-running`
- collect coverage from a kernel module — {ref}`A kernel module <coverage-kernel-module>`
- collect coverage from a container — [A container image](setup/coverage.md#a-container-image), or a product installed in a compose container: {ref}`coverage-container-host-example`
- leave third-party code out of the numbers — {doc}`cli/cov/exclusions`
- make a very large coverage report smaller, or turn off per-run or per-product detail — {ref}`Very large projects: leave a breakdown out <coverage-report-breakdown>`
- color coverage red, yellow or green against my own cutoffs — {ref}`Report thresholds <coverage-report-thresholds>`
- make `otto cov report` fail a CI job when coverage is below a floor — {ref}`Failing a run below a floor <coverage-fail-under>`
- fix "coverage data does not match the current product build" — {ref}`Stale builds and moved commits <coverage-report-stale-builds>`

## Monitor a run

- watch CPU and memory on my hosts live — {doc}`cli/monitor/live`
- monitor hosts while my tests run — [Monitoring a run](cli/test/index.md#monitoring-a-run)
- open a capture someone sent me — {doc}`cli/monitor/review`
- mark an event on the charts — [Marking events](cli/monitor/dashboard.md#marking-events)
- chart numbers from my own log files — [CSV metric files](cli/monitor/metrics.md#csv-metric-files)
- serve the dashboard over HTTPS — [Enabling TLS](cli/monitor/serving.md#enabling-tls)

## Use Docker

- deploy my first container — {ref}`First deploy <docker-first-deploy>`
- fix a container that stops as soon as it starts, so `up` registers no host — {ref}`First deploy <docker-first-deploy>`
- build my images — {doc}`cli/docker/build`
- put a file from elsewhere in the project into an image's build context — {ref}`A built image with lab data <docker-deliverable>`
- write a compose file whose values come from the lab (a lab host's address, an interface, or your own free-form data in `metadata`) — {ref}`A built image with lab data <docker-deliverable>`, with every reference in {ref}`Fact references <docker-fact-references>`
- bring up a compose stack on the lab — {doc}`cli/docker/compose/up`
- make a compose stack a product that `otto run install` builds and brings up and `otto run cleanup` takes down — {ref}`The docker_compose kind <docker-compose-kind>`, worked end to end in {ref}`Make the stack a product <docker-deliverable-product>`
- swap a mock service for the real one — [Provider competition: swapping a mock for the real thing](cli/docker/use-cases.md#provider-competition-swapping-a-mock-for-the-real-thing)
- run commands inside a container like any host — {ref}`Container hosts <docker-container-hosts>`

## Share a lab

- check that I hold the lab's reservation — {doc}`cli/reservation/check`
- get past a reservation that refuses me — [When a reservation refuses you](use/joining.md#when-a-reservation-refuses-you)
- skip the reservation check in an emergency — {doc}`cli/reservation/skipping`
- leave the lab as I found it — [Leave it as you found it](use/joining.md#leave-it-as-you-found-it)

## Configure my projects and otto itself

- add a flag of mine to otto's commands, not only the ones I wrote — [A project-wide option](setup/options-classes.md#a-project-wide-option)
- add a flag to every `otto run` command — [Naming commands](setup/options-advanced.md#naming-commands)
- add a flag to one command I wrote — [Options](setup/writing-instructions.md#options)
- give one of my flags a value from an environment variable, without typing it — {ref}`Where a value comes from <option-value-sources>`
- make one of my flags work in every project I load — [Multiple projects](configuration/settings.md#multiple-projects), and when a project's flags drop out: [When a project is out of scope](setup/options-advanced.md#when-a-project-is-out-of-scope)
- use two projects in one run — [Multiple projects](configuration/settings.md#multiple-projects)
- choose which projects take part in a run — {doc}`cli/projects`
- make one project depend on another — [Declaring dependencies between projects](configuration/settings.md#declaring-dependencies-between-projects)
- set my lab sources and other settings once for all my projects — [User-level settings](configuration/settings.md#user-level-settings)
- move all of otto's files (home, cache, run output) somewhere else — {doc}`cli/workspace-home`
- send each run's logs and artifacts somewhere else — {doc}`cli/output-directories`
- try a different otto release in this environment, once — {ref}`Installing a different otto <installing-a-different-otto>`
- see every environment variable otto reads — {doc}`cli/environment-variables`
- clear otto's cache — [clear](cli/cache/index.md#clear)
- see which labs and hosts otto has loaded — {doc}`cli/global-options`
- see what is in otto's cache — [info](cli/cache/index.md#info)
- see what is in the project's Python environment — {doc}`cli/env/show`
- check my settings and lab files as I type them in my editor — {doc}`cli/schema/editors`, from the files {doc}`cli/schema/export` writes

## Extend otto

- use otto from a Python script — [Recommended: open_context()](extend/python-library.md#recommended-open_context)
- add my own `otto` subcommand — [Registering a top-level command](extend/extending-cli.md#registering-a-top-level-command)
- support a device otto doesn't support yet — {doc}`extend/custom-host-classes`
- chart metrics from my own command output — {doc}`extend/custom-parsers`
- get a command's output back as typed objects — {doc}`extend/parse-command-output`
- connect otto to my team's reservation system — {doc}`extend/reservation-backends`
- check reservations from my own tool — {doc}`extend/reservation-library`
- read hosts from my own inventory system — {doc}`extend/inventory-backends`
