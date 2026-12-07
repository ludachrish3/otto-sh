---
name: otto-labs
description: "Describe hosts and labs for otto: a lab.json or lab.jsonnet file, its labs table, elements and host entries (ip, os_type, creds, hop), the [[lab.sources]] entry that reads them, and checking a host with --list-hosts, --show-lab and `otto host <id> probe`. Use when the user adds a device, a lab or a jump host, or otto says a lab is not declared or a host id is unknown. Not for the rest of .otto/settings.toml or OTTOPATH (otto-projects), instructions (otto-instructions) or tests (otto-tests)."
---

# Describing hosts and labs

<!-- skill:preamble -->

## The common path, step by step

The example project is `acme`; its lab `bench` holds one device, `devbox`, beside
the built-in `local` host. In the user's project, `otto --list-labs` shows its labs
and `otto --lab <lab> --list-hosts` its hosts; read its lab files before editing.

### 1. Where the lab data comes from

<!-- skill:fact lab-source -->
<!-- skill:fragment lab-source -->

Add only the `[[lab.sources]]` table to the project's existing `.otto/settings.toml`;
`name` and `version` are already there. `paths` lists directories (each searched
for `lab.json`), `.json` files or globs, relative to the project root. Several
entries are all read, in order; a later one replaces an earlier one's element of
the same name.

### 2. The lab file, `lab_data/lab.json`

<!-- skill:fact minimal-lab -->
<!-- skill:fragment minimal-lab -->

<!-- skill:fact labs-table -->
<!-- skill:fact element-host-id -->
<!-- skill:fact probe-pin -->
<!-- skill:derived docs/configuration/lab-config.md#a-minimal-lab sha=b2bb20b92a14 -->
A lab exists only once the top-level `labs` table names it: here `"bench": {}`. An
**element** (one piece of equipment: a box, a chassis, a VM) joins labs through its
own `labs` list, regexes matched against the whole lab name (`"bench"` joins
`bench` only; `"bench.*"` joins `bench2` too), and every host of the element is in
those labs. Hosts are listed only inside an element's `hosts`. A host entry has no
`id` field: its id is the element's name, here `devbox`.

`otto --lab bench --list-hosts` lists `devbox` beside `local`, and
`otto --lab bench --show-lab` shows each host's address and transports. Then, for a
Unix host, probe it and paste the pin it prints into its entry (step 5):
`otto --lab bench host devbox probe`.
<!-- skill:end-derived -->

<!-- skill:derived docs/configuration/lab/host-identity.md#host-identity sha=c5ecb70ac80b -->
An element with several hosts sets a `board` (and optionally a `slot`) on each, and
the id joins them: element `test1`, board `bb`, slot `0` is `test1-bb-0`. Names are
slugged: lower case, every run of other characters one `-`.
<!-- skill:end-derived -->

**Mistake: the old shape, hosts in a top-level `hosts` array.** Every command that
loads the lab refuses it:

<!-- skill:fact old-hosts-array -->
<!-- skill:capture skills-mistake-old-hosts-array lines=1-2 -->

Fix: one element per device under `elements`, its `labs` on the element.

**Mistake: a lab no `labs` table declares.** `otto --lab nope --list-hosts` says
`Lab 'nope' is not declared by any configured source`. Add it to `labs`, and make
the element's `labs` list match it.

### 3. The host's fields

`ip`, `os_type` (`"unix"` for a Linux or BSD machine; the default) and `creds`, a
list of `{"login": ..., "password": ...}` tried in order, are the usual three. The
full list, with types, is in `.otto/schemas/unix-host.schema.json` after
`otto init --schemas`, or in the source pointer below.

**A host on another SSH port** (any port but 22) sets it in `ssh_options`, or
`probe` and every command fail to connect. An element `sshbox` on port 2222, as
another entry in `elements`:

<!-- skill:file docs/examples/agent-skills/lab_more/lab.json lines=15-26 -->

<!-- skill:fact hop -->
<!-- skill:derived docs/configuration/lab/hops-and-embedded.md#hops sha=cc9d2c889958 -->
A host reached through a jump host names it in `"hop"`, the jump host's id. otto
tunnels through it for every connection to that host, always over SSH, so the
hop host needs SSH creds even for a telnet target. Hops chain (a hop may have its
own `hop`), and a hop needs no entry in the lab's `links`. A board behind
`devbox`:
<!-- skill:end-derived -->

<!-- skill:file docs/examples/agent-skills/lab_more/lab.json lines=27-38 -->

`otto --lab bench --show-lab` then shows the route, without connecting to anything:

<!-- skill:capture skills-hop-lab lines=11-13 -->

### 4. Check what the lab holds

<!-- skill:fact list-hosts -->
<!-- skill:capture skills-list-hosts -->

`otto --list-labs` lists, per project, the labs it applies to (needs no `--lab`).
`otto --lab bench --show-lab` prints each host's address and transports.

<!-- skill:fact lab-patterns-inactive -->
<!-- skill:derived docs/configuration/lab/project-scope.md#project-scope-active sha=9d4b03a25b88 -->
**Mistake: a lab the project's `lab_patterns` do not match.** The project takes no
part in that lab: it is *inactive*. `otto --list-labs` leaves the lab out, the
project's tests are not collected, and its instructions are refused with a line
naming the patterns and offering `-l <a matching lab>` or `-I <project>`. Rename the
lab to match, or widen `lab_patterns` in `[project]` (regexes, whole-name match).
<!-- skill:end-derived -->

### 5. Probe and pin

<!-- skill:derived docs/configuration/lab/probing-hosts.md#the-step sha=64ab15d07f44 -->
Once the host answers, `otto --lab bench host devbox probe` prints each capability
it measured, then a pin to paste: JSON members such as `"command_frame": "bash"` and
`"userland_options": {...}`. Paste them into that host's entry in the lab file, then
probe again: the pasted values now read `declared`. Unpinned, every command that
needs the host's userland probes it again. A partial pin is normal: leave out what
the probe did not settle, and never fill a value in by hand. `local`, embedded and
container hosts need no pin.
<!-- skill:end-derived -->

**Mistake: reading a probe that could not connect as a result.** `probe` exits 0
either way. It connected when its term protocol's row (`ssh` by default) in the
protocols table reads `supported`, detail `login '<user>': session opened` (the
table may wrap it over two lines), and the values read `probed`. If it could not,
every value reads `assumed`, it says `Nothing settled, so there is nothing to pin`,
and that row says why:

<!-- skill:fact probe-failure -->
<!-- skill:capture skills-probe-unreachable lines=37-40 -->

Fix `ip`, `ssh_options.port`, `creds` or `hop`, and probe again.

### 6. More than one lab, and templates

<!-- skill:fact combine-labs -->
<!-- skill:derived docs/overview.md#labs sha=cfe7e4c86159 -->
`--lab bench+rig` loads both labs at once, their hosts combined.
<!-- skill:end-derived -->

<!-- skill:fact jsonnet -->
<!-- skill:derived docs/configuration/lab/templating.md#lab-templating sha=b4a3c2770762 -->
When many labs share one shape, a `[[lab.sources]]` entry with
`backend = "jsonnet"` renders Jsonnet files into lab documents read like `lab.json`;
`otto lab render` prints what it renders. Hand-written `lab.json` is the default.
<!-- skill:end-derived -->

## Done when

- [ ] `otto --list-labs` lists the lab under the project.
- [ ] `otto --lab <lab> --list-hosts` lists the host's id.
- [ ] `otto --lab <lab> host <id> probe` connects (its term protocol's row, `ssh`
      by default, reads `supported`), and its pin is pasted into the host's entry
      in the lab file.
- [ ] `otto --lab <lab> --show-lab` shows the address you meant.

## Where to look in the source

The fields every host entry takes (`ip`, `creds`, `os_type`, `hop`, ...):
<!-- skill:pointer otto.host.specs:HostSpec span=60 -->

The fields a Unix host adds (`ssh_options`, `valid_terms`, `userland_options`, ...):
<!-- skill:pointer otto.host.specs:UnixHostSpec span=50 -->

The keys of `ssh_options` (`port`, ...):
<!-- skill:pointer otto.host.option_specs:SshOptionsSpec span=30 -->

The fields an element takes:
<!-- skill:pointer otto.models.lab:ElementSpec span=40 -->

Further reading: https://otto-sh.readthedocs.io/en/stable/configuration/lab-config.html
