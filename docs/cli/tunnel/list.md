# otto tunnel list

*Reference.*

List every live tunnel otto finds on the lab's hosts, with its endpoints, hops,
port and status. For the lab's static links, see {doc}`../link/list`.

## Synopsis

```text
Usage: otto tunnel list [OPTIONS]

List the live tunnels, as observed on the hosts.
```

`list` takes no options of its own. It scans every `has_bash` host in the
lab for tunnel processes and prints what it finds: the running processes are
the record, and there is no other (see {doc}`identity`). It reads the whole
lab, not just the run's scope, so a tunnel stays visible after its hosts
leave the scope.

## Examples

List the live tunnels in the lab `unix`:

```console
$ otto --lab unix tunnel list
```

See what a list would do without contacting a host:

```console
$ otto -n --lab unix tunnel list
dry run — no device was contacted, so no host was scanned; otto cannot say which tunnels are live, which are degraded, or which hosts are unreachable
```

## Reading the table

The output is a table without borders with one row per live tunnel, under these
headings:

```text
ID  ENDPOINTS  VIA  PORT  PROTO  AGE  STATUS
```

A three-hop TCP tunnel on port 8080 through `test3`, for example, reads
`tun-f68934aae535-8080` under `ID`, `test1@eth2 <-> test2@eth2` under
`ENDPOINTS` and `test3` under `VIA`.

| Column | What it holds |
| ------ | ------------- |
| `ID` | The tunnel's id, to pass to `otto tunnel remove`. |
| `ENDPOINTS` | The two ends, each as `host@interface`, with `-` where `--hosts` named no interface. |
| `VIA` | The middle hops in path order, then `→ <dest>` when the tunnel has a `--dest`; `-` when there is neither. |
| `PORT` | The service port. |
| `PROTO` | `tcp` or `udp`. |
| `AGE` | The age of the oldest process found, as whole seconds, minutes, hours or days (`45s`, `12m`, `3h`, `2d`). |
| `STATUS` | The tunnel's health; see below. |

`STATUS` is one of:

- **`ok`**: every expected process was found. A tunnel runs two processes on
  each host of its chain.
- **`degraded (<found>/<expected>)`**: some processes are missing on hosts
  that answered. A degraded tunnel may carry traffic in one direction only,
  or not at all. Rebuild it with `otto tunnel add … --ensure`, or remove it.
- Either form with a trailing **`?`**, such as `ok?` or `degraded (4/6)?`: at
  least one host in the chain could not be scanned this time, so a missing
  process there is unknown, not gone.

A lab with no live tunnels prints no table.

## Partial scans

When a host does not answer, `list` still prints every tunnel it found on the
hosts that did, then names the hosts it could not reach:

```text
partial scan — could not reach: test3
```

It never silently drops a host from the picture; see {doc}`portability`.

## Completion cache

Each real `list` also refreshes the cache that `otto tunnel remove <TAB>`
completes from, with the ids it found (see
[Shell completion](index.md#shell-completion)). A dry run leaves the cache
alone.

## Exit codes

`list` exits 0 whenever it could scan, partial scans included. It exits 1
when it never gets that far: the lab cannot be loaded, or the reservation
gate refuses the run (see {doc}`../reservation/index`).

## See also

- {doc}`add` and {doc}`remove`.
- {doc}`identity`, for how tunnel ids and discovery work.
- {doc}`../link/list`, for the links tunnels ride.
- {doc}`../monitor/dashboard`, whose topology view shows the same tunnels live.
