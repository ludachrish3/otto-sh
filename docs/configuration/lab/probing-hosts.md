(probing-hosts)=

# Probe and pin every Unix host

*How-to guide.*

Record each Unix host's userland once, so later commands need not probe it
again. For what each recorded capability means, see
{doc}`../../cli/host/capabilities/userland`.

Run `otto --lab <lab> host <id> probe` once for every Unix host, BusyBox
included, and paste what it prints into the host's entry. Probe once the host
answers its first command.

## Why

Unpinned, every otto command that needs a host's userland probes it again,
which is slow on BusyBox, and every sudo `exec` after a refused password
counts against the account's lockout; {ref}`userland-when-otto-asks` and
{ref}`sudo-form` have the rules.

## The step

Once a Unix host answers its first command, probe it:

```bash
otto --lab <lab> host <id> probe
```

It prints every capability with its value and its source, then its
{doc}`protocol survey <../../cli/host/capabilities/protocols>`, then one pin
for the whole host: JSON members to paste as they stand. On a new host that
answers every question, the pin starts like this:

```json
"command_frame": "bash",
"userland_options": {
  "applet_base64": "absent",
  "applet_nc": "present",
  "applet_poweroff": "absent",
  "applet_scp": "absent",
  "applet_shutdown": "absent",
  "applet_uudecode": "absent",
  "applet_uuencode": "absent",
  "base64_flag": "absent",
  "checksum": "md5sum",
  "elevation": "sudo",
  "stat_size": "stat",
  "sudo_form": "shell",
  "timeout_style": "coreutils"
}
```

When the survey disagrees with the lab record, the same block goes on with
`valid_terms`, `valid_transfers` or a `*_options` fragment. Paste every
member into the host's entry (see [Where the pins go](#where-the-pins-go)),
then probe again: the pasted values now show in the `declared` column, each
`verified`, and `probe` exits 0. If a note under the pin names a key it did
not print, such as `ssh_options`' `"extra"`, keep that key when you paste.

Only settled answers appear in the pin, so a partial pin is normal. Leave
`assumed` or `unmeasured` values unset, and never fill them in by hand; a
later probe may measure them.

For a host behind a hop that you reach by telnet or over a console, `probe` also
says whether commands can be made faster, and prints that setting apart from the
pin ({ref}`telnet-through-a-hop`).

## Where the pins go

- **A host in a lab file:** its host entry.
- **A host from a JSON or NetBox inventory:** the lab file's host entry, beside
  its `inventory` key, never the inventory record
  ({doc}`inventory-references`).
- **A host from a custom host source:** the host record that source emits. A
  later json source that restates the element replaces it whole, so it cannot
  add only a pin ({doc}`../host-sources`).

Product `[host_preferences]` can override option tables, `userland_options`
among them ({doc}`../host-options`).

## When to probe again

After a software or image change on the host, probe it again. A probe that
exits with code 3 has found lab data that no longer works. `probe`
measures the declared values too: each one that can no longer work is
`contradicted`, gets a warning, and makes `probe` exit 3, and the pin
carries the measured value in its place. Paste the pin again. Ordinary
commands never measure a declared value, so until you do, they keep using
the old one ({ref}`probe-verdicts`).

Only what the host's entry writes is declared: a menu or port it inherits
from a default or an OS profile shows as drift and changes the pin, but never
makes `probe` exit 3. Two contradictions have no value to paste, so a line
under the pin says what to fix by hand: a login that failed (its row in the
`protocols` table says what otto saw, such as a refused cred or a host key otto does not accept),
and a menu in which nothing works ({ref}`protocol-survey-drift`).

To check a whole lab, probe each host: exit 3 marks the hosts whose lab data
declares something that no longer works.

## Hosts that need no userland pin

Embedded, Docker-container and `local` hosts have no userland resolver, so
they need no userland pin. `probe` still runs its protocol survey on them.

## Detail

- {doc}`../../cli/host/capabilities/userland`: every capability, its sources,
  and how `sudo_form` is measured.
- {doc}`../../cli/host/capabilities/protocols`: the survey's tiers, states and
  pin.
