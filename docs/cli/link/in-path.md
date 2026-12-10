# In-path impairment

*Reference.*

Run a link's impairment on an in-path middlebox host instead of the link's own
endpoints. To impair the endpoints themselves, see {doc}`impair`.

## Endpoint mode and in-path mode

By default, a link is impaired in **endpoint mode**: each direction is
impaired on the interface it leaves from, the `interface` its starting
endpoint names in the link's `endpoints` (see {ref}`lab-links`).

A link can instead name an **in-path middlebox**: a third host that the
link's traffic passes through, such as a router between the two endpoints.
Set the link's `impair` field to that host's id, and both directions are
impaired on the middlebox:

```json
{
    "name": "dataplane",
    "endpoints": [
        { "host": "test1", "interface": "eth1.100" },
        { "host": "test2", "interface": "eth1.200" }
    ],
    "impair": "test3"
}
```

Here traffic from `test1` to `test2` is impaired on the `test3` interface
that faces `test2`, and the reverse on the interface that faces `test1`. You
never declare those interfaces: otto finds them by matching each endpoint's
address against the subnets in the middlebox's live address table (`ip -o
addr show`). A middlebox that is not actually in the path has no interface on
an endpoint's subnet, and the impair fails with an error rather than
impairing the wrong interface. See {doc}`../../architecture/subsystems/network`
for how that resolution works.

If a facing interface is one otto depends on, for example the one it logs in
to the middlebox through, the impairment there sits behind a guard (see
{doc}`safety`).

## What the middlebox needs

Only the middlebox needs `"netem_capable": true` in its host entry, since it
is the only host otto changes (see
[Which hosts otto impairs](index.md#which-hosts-otto-impairs)). The endpoints
need nothing for `impair` and `repair`. `otto link check` checks the
middlebox; with `--live` it also runs probes between the endpoints (see
{doc}`check`).

The middlebox can never be the machine otto runs on: the local host is otto's
own path to the lab, so otto refuses a link that names it as `impair`.

## Using an in-path link

The commands are the same as for any link:

```console
$ otto --lab unix link impair dataplane --delay 50
$ otto --lab unix link impair dataplane --loss 1 --from test1
$ otto --lab unix link list
$ otto --lab unix link repair dataplane
```

- `--from` still names one of the link's two endpoints, never the middlebox.
  `--from test1` impairs the `test1`→`test2` direction, on the middlebox
  interface that faces `test2`.
- `otto link list` shows the middlebox in the `via` column:

  ```text
  dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: -  b->a: -
  ```

- A dry run cannot name the middlebox's interfaces, because it reads no
  address table, so it previews no command for an in-path link (see
  [Previewing: `--dry-run`](index.md#previewing---dry-run)).

## Where impairment happens, and with what

The link's `impair` field and a host's `impairer` field answer different
questions. `impair` says where a link is impaired: on which host. A host's
`impairer` pin says how: which `LinkImpairer` implementation otto uses on that
host (see [Custom impairers](../../extend/network-api.md#custom-link-impairers)).
One field per concern.

## Links that share a middlebox interface

A netem qdisc attaches to an interface, not to a flow. If two links resolve
their placements to the same middlebox interface, for example two endpoints
on one segment behind the middlebox, impairing one link impairs both:

- they share one qdisc, and a second `impair` merges over the first exactly as
  a re-impair of the same link would;
- `otto link list` truthfully reports both links impaired;
- an `--expire` timer belongs to the interface too: impairing either link
  again without `--expire` cancels it, and repairing either link cancels it.

otto has no per-destination impairment on a shared interface. In the common
layout, one middlebox interface per segment, placements never collide.

## See also

- {doc}`impair` and {doc}`repair`, which work the same on an in-path link.
- {doc}`safety`, whose guard also covers a middlebox interface otto depends
  on.
- {ref}`lab-links`, for the `links` section and its fields.
