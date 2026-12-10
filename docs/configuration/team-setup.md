(team-setup-checklist)=

# Setting up otto for a team

*How-to guide.*

Make the one-time decisions a team needs when it adopts otto, as a checklist.
To scaffold a first project and run a first command, see
{doc}`../setup/shared-setup`.

Most of otto's configuration is decided once, for the whole team, and
committed with the code. New contributors then clone the repository, point
`OTTOPATH` at it and run. Work through these steps once when you adopt otto.

## 1. Scaffold the project

Run `otto init` at the repository root:

```console
$ cd /work/acme
$ otto init --all --name acme
```

It writes:

- `.otto/settings.toml`, with `name`, `version`, the `libs`, `tests` and
  `init` paths, one `[[lab.sources]]` entry, and every optional table present
  but commented out ({doc}`settings`).
- The editor schemas under `.otto/schemas/`, with `.vscode` wiring
  ({doc}`../cli/schema/editors`).
- An example lab under `lab_data/`: a `lab.json` whose host takes its address
  from `inventory.json` and its credentials from `creds.json`, wired up by the
  `[inventory]` and `[creds]` tables in the settings. `--inline-hosts` writes
  one `lab.json` with the address and credentials on the host instead.
- An example instructions module and example tests. The module's
  `ProjectOptions` class is registered for every command and read by the
  tests, so `otto test TestExample` and `otto run acme-smoke` share an
  `--acme-message` flag out of the box.

`otto init --all` scaffolds every missing area with no prompts; a bare
`otto init` asks about each missing area. After an otto upgrade,
`otto init --schemas` refreshes the generated schemas. See
{doc}`../installation` and {doc}`../cli/init`.

## 2. Choose where the hosts come from

Keep the team's lab files in a lab repository of their own. Each user clones
it and declares it once, by name, in `~/.otto/settings.toml`, and the project
references that name:

::::{md-tab-set}
:::{md-tab-item} Each user's ~/.otto/settings.toml
```toml
[[lab.sources]]
name = "site-labs"
backend = "json"
paths = ["~/src/acme-labs/labs"]
```
:::
:::{md-tab-item} The project's .otto/settings.toml
```toml
[[lab.sources]]
key = "site-labs"
```
:::
::::

`otto init --lab-source site-labs=/home/me/src/acme-labs/labs` writes both halves for
you: the reference in the project, and the user entry when your file has no
source of that name ({ref}`init-lab-source`).

Declare a source in the project itself only for lab data tied to the project
and the product under test ({ref}`choosing-where-a-lab-source-lives`); that is
the `json` entry `otto init` scaffolds, reading `lab.json` under `lab_data/`.
Add an entry for a CMDB or inventory API if you have one, and mind the order:
sources are read in order and a later one overrides an earlier one, one
element (or one `labs` table entry) at a time, which is how a project layers
its own equipment over a global database. See {doc}`host-sources`.

If your machines' addresses and credentials already live in an inventory such
as NetBox, read them from there instead of copying them into `lab.json`
({doc}`adopting-an-inventory`).

## 3. Probe and pin every Unix host

Run `otto host <id> probe` once per Unix host, BusyBox included, and paste
the pin it prints into the host's entry:

```console
$ otto --lab acme-bench host router1 probe
```

Unpinned, every otto command that needs a host's userland probes it again.
{doc}`lab/probing-hosts` shows what the pin looks like and where it goes.

## 4. Decide on reservation gating

Leave the `[reservations]` table out for sandbox labs: no table means no gate.
For a shared rack, wire the table to your scheduler so otto refuses to run
against resources someone else holds:

```toml
[reservations]
backend = "json"

[reservations.json]
path = "lab_data/reservations.json"
```

Tell the team about the `--holder` and `-R` / `--skip-reservation-check`
overrides *before* they need them. See {doc}`../cli/reservation/index`.

## 5. Register shared code

Put instruction and option modules under `libs` and list them in `init`; that
is also where options classes register for `otto run` and `otto test`. Tests
are plain pytest files under `tests`:

```toml
libs = ["pylib"]
tests = ["tests"]
init = ["acme_instructions"]
```

See {doc}`../cli/run/index`, {doc}`../cli/test/index` and
{doc}`../setup/options-classes`.

## 6. Set per-product preferences

Optionally, set connection preferences for whole groups of hosts with
`[host_preferences]`, and name bundles of host defaults with `[os_profiles]`:

```toml
[host_preferences.".*".ssh_options]
connect_timeout = 5.0

[os_profiles.slow-unix]
base = "unix"
init_timeout = 30.0
```

See {doc}`lab/host-preferences` and {doc}`os-profiles`. If your CI runners
connect to lab hosts over SSH, decide how they check host keys now
({doc}`host-keys-in-ci`).

## 7. Turn on tab completion

Each user runs `otto --install-completion` once; see
{ref}`enabling-tab-completion`.

## 8. Add TLS to the dashboard (optional)

Plain HTTP with a per-run access key is the default and needs no setup; add
TLS only if a lab needs it. A team owner creates a certificate authority once
and distributes trust to viewers; each machine that runs `otto monitor` then
gets its own certificate, and the project's `settings.toml` gains a
`[monitor]` table pointing at it:

```toml
[monitor]
tls_cert = "~/.otto/tls/monitor-cert.pem"
tls_key = "~/.otto/tls/monitor-key.pem"
```

{doc}`../cli/monitor/tls-certificates` gives the steps.

## Check a custom backend against otto's contract

If the team writes its own lab source, inventory, creds store or reservation
backend, otto ships conformance helpers you can call from your own test
suite: `otto.testing.assert_lab_repository_conforms`,
`otto.testing.assert_inventory_conforms`,
`otto.testing.assert_creds_store_conforms` and
`otto.testing.assert_reservation_backend_conforms`.
