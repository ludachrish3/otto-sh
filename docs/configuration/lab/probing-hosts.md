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

If otto cannot open a session on the host, it prints one error line saying
why and exits non-zero ({ref}`what a failed probe prints <probe-no-session>`); fix the host's entry and probe
again. Otherwise it prints every capability with its value and its source, then the settled
answers as a pin to paste, then its {doc}`protocol survey
<../../cli/host/capabilities/protocols>`, which ends with a menu or port pin
of its own when the survey disagrees with the lab record. The userland pin
looks like this:

```json
"command_frame": "bash",
"userland_options": {
  "elevation": "sudo",
  "sudo_form": "shell",
  "timeout_style": "coreutils",
  "applet_base64": "present"
}
```

Paste both members into the host's entry (see
[Where the pins go](#where-the-pins-go)), then probe again: the pasted values
now read `declared`. The survey's menu lines print as `valid_terms = [...]`
and `valid_transfers = [...]`; in a JSON lab file, write each as a JSON
member, such as `"valid_terms": ["ssh"]`. {doc}`../../cli/host/capabilities/protocols`
shows the survey's whole pin and when it prints one.

Only settled answers appear in the pin, so a partial pin is normal. Leave
`assumed` or `unmeasured` values unset, and never fill them in by hand; a
later probe may measure them.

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

After a software or image change on the host, remove the affected
declarations from its `userland_options` first, and its `command_frame` if the
shell changed, because a declared value is never measured again. Then probe and paste again.

## Hosts that need no userland pin

Embedded, Docker-container and `local` hosts have no userland resolver, so
they need no userland pin. `probe` still runs its protocol survey on them.

## Detail

- {doc}`../../cli/host/capabilities/userland`: every capability, its sources,
  and how `sudo_form` is measured.
- {doc}`../../cli/host/capabilities/protocols`: the survey's tiers, states and
  pin.
