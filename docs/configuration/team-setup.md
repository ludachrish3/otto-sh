(team-setup-checklist)=

# Setting up otto for a team

*How-to guide.*

Make the one-time decisions a team needs when it adopts otto, as a checklist.
To scaffold a first project and run a first command, see
{doc}`../setup/shared-setup`.

Most of otto's configuration is a **one-time, team-level** decision. New
contributors then just clone and run. Work through this map once when adopting
otto for a team:

1. **Run `otto init`** — scaffolds `.otto/settings.toml` (`name`, `version`, a
   `[[lab.sources]]` entry (an example json source by default, or a reference
   to a user lab source with `--lab-source`), and the `libs` / `tests` / `init` paths —
   {doc}`settings`) with every optional section present but commented out, the
   generated editor schemas
   (`.otto/schemas/` + `.vscode` wiring, see {doc}`../cli/schema/editors`), an example
   lab host, and an example instructions module whose `ProjectOptions` class is
   registered for every command and read by the example tests — so in the
   `acme` project `otto test TestExample` and `otto run acme-smoke` share an
   `--acme-message` flag out of the box. `otto init --all`
   scaffolds everything with no prompts; bare `otto init` asks per missing
   area; `otto init --schemas` also *refreshes* the generated schemas after an
   otto upgrade. See {doc}`../installation` and {doc}`../cli/index`.
2. **Choose your host sources** — keep the team's lab files in a lab
   repository of their own: each user clones it and declares it once in
   `~/.otto/settings.toml`, and the project references it by name
   (`key = "site-labs"`). Declare a source in the project only for lab data
   tied to the project and the product under test
   ({ref}`choosing-where-a-lab-source-lives`); that is the `json` entry
   `otto init` scaffolds, reading `lab.json` under `lab_data/`.
   Add an entry for a CMDB or inventory API if you have one, and mind the
   order: sources are read in order and a later one overrides an earlier one,
   one element (or one `labs` table entry) at a time, which is how a project
   layers its own equipment over a global database. See {doc}`host-sources`.
3. **Probe and pin every Unix host** — run `otto --lab <lab> host <id> probe`
   once per Unix host, BusyBox included, and paste the pin it prints into its
   entry. Unpinned, each otto command that needs a host's userland probes it
   again. {doc}`lab/probing-hosts` shows what the pin looks like and where it
   goes.
4. **Decide on reservation gating** — leave it off (`backend = "none"`, the
   default) for sandbox labs, or wire `[reservations]` to your scheduler so otto
   refuses to clobber a held rack. Tell the team about the `--holder` and
   `-R` / `--skip-reservation-check` break-glass overrides *before* they need
   them. See {doc}`../cli/reservation/index`.
5. **Register shared code** — put instruction/option modules under `libs` and
   list them in `init`; that is also where options classes register for
   `otto run` and `otto test`. Tests are plain pytest files under `tests`. See
   {doc}`../cli/run/index`, {doc}`../cli/test/index` and
   {doc}`../setup/options-classes`.
6. **Set per-product preferences** — optional `[host_preferences]` /
   `[os_profiles]` ({doc}`lab/host-preferences` and {doc}`os-profiles`).
7. **Enable tab completion** — see {ref}`enabling-tab-completion`.
8. **(Optional) Add TLS to the dashboard** — plain HTTP plus a per-run
   access key is the default and needs no setup; add TLS only if a lab
   needs it. A team owner creates a CA once and distributes trust to
   viewers; each machine that runs `otto monitor` then gets its own leaf
   cert, and the project's `settings.toml` gains a `[monitor]` table pointing
   at it. {doc}`../cli/monitor/tls-certificates` gives the steps.

Each backend choice is verifiable: otto ships conformance helpers
(`otto.testing.assert_lab_repository_conforms` /
`assert_reservation_backend_conforms`) so a custom host source or reservation
backend can be checked against otto's contract in your own test suite.
