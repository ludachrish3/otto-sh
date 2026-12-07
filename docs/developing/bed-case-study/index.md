# Case study: otto's own test bed

otto's own suites run against a shared test bed: four Ubuntu VMs, five
BusyBox guests, seven Zephyr targets and a Python REPL host. The pages below
describe that bed the way any team would describe its lab to otto, as the
checked-in project `docs/examples/getting-started/`. Each page takes one part
of the job, shows the real configuration and code, and shows what otto prints
when it runs against the bed.

The pages, in reading order:

- {doc}`defining-hosts/index`: the project's settings and the lab file,
  written as a Jsonnet template, with one page per host family.
- {doc}`customizations`: the project code a host needs beyond its lab entry,
  such as a login proxy, a session-setup hook and custom metrics.
- {doc}`boards-of-interest`: narrowing the bed to the hosts this project works
  on.
- {doc}`reservations`: refusing to run on hardware someone else holds.

(bed-example-projects)=

## Getting the example projects

Download {download}`getting-started.tar.gz </_static/generated/examples/getting-started.tar.gz>`
and unpack it:

```bash
tar xzf getting-started.tar.gz
```

The archive holds two projects, side by side. `getting-started/` is the one these
pages define. {doc}`defining-hosts/inventory` uses the second,
`getting-started-inventory/`, which loads the first one's code from
`../getting-started/libs`, so keep the two beside each other. otto finds a
project through `OTTOPATH`
([Environment variables](../../cli/environment-variables.md)).

```{toctree}
:maxdepth: 1

defining-hosts/index
customizations
boards-of-interest
reservations
```
