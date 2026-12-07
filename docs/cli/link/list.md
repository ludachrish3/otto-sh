# otto link list

*Reference.*

List the lab's static links, with each link's middlebox and its impairments in
each direction. For the live tunnels, see {doc}`../tunnel/list`.

```bash
otto --lab unix link list
```

Prints one line per static link:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: delay 10ms  b->a: -
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: -  b->a: -
```

- **via** is the link's `impair` middlebox host id, or `-` for endpoint mode.
- Each direction's text is either a compact parameter summary (`delay 10ms
  loss 2%`) for a whole-link impairment, `port-scoped (N)` for N active
  selectors (each printed on its own indented row below — see
  [Listing: selector rows](#listing-selector-rows)), `foreign qdisc —
  not otto's` for a root qdisc otto did not generate, `-` for a clean
  (unimpaired) placement, or `?` when that placement's host couldn't be
  reached this pass — absence there means "unknown," not "clean."
- A link that can't be impaired shows `n/a` in both direction columns and
  states why on its own indented row:

  ```text
  dut--gw  gw@- <-> dut@-  via -  a->b: n/a  b->a: n/a
    not impairable: 'gw', 'dut' has no named interface
  ```

  Every *implicit* link lands here, so on a lab that declares no links of its
  own this is the entire table. The reason is a refusal that needs no
  device: no named interface, the local host as an endpoint, or a host not
  marked `netem_capable`. See [Refusals](safety.md#refusals).

  The structural half is also available on its own, as
  `otto.link.placement.impairment_refusal(link=link)` — no lab, no `await`, no live
  address fetch; `find_link` resolving a link does not mean `impair` can act on
  it. It takes the directions you mean, and they matter: a link between one
  interfaced host and one bare host is refused both ways but accepted for
  `--from` the interfaced end.

  :::{warning}
  Impairing such a half-interfaced link with `--from` currently strands it.
  `list` reports the link `n/a` in both columns (it asks about both
  directions, and one is refused), `repair --all` skips it for the same
  reason, and `repair <link>` refuses outright — so the impairment is live,
  invisible, and clearable only by hand with `tc`. Give both endpoints a named
  interface before impairing them.
  :::

A direction whose tree has a guard gets one more indented row. It names the
host, the interface and the traffic that stays unimpaired there (see
{doc}`safety`):

```text
uplink  test2@eth0 <-> test1@eth0  via -  a->b: loss 100%  b->a: -
  a->b exempt on test2/eth0: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

If any link's state came back partial (at least one placement host was
unreachable), `list` still prints every row it *could* read, then adds a
trailing `partial scan — could not fully read: <ids>` warning rather than
silently dropping those links from the picture.

## Listing: selector rows

`otto link list` prints one indented line per active selector under its
link's normal summary row:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: port-scoped (1)  b->a: -
  a->b  5201/tcp  delay 200ms
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: foreign qdisc — not otto's  b->a: -
```

A direction's summary column reads `port-scoped (N)` when that placement
carries N active selectors, in place of a parameter summary or `-`. A
placement carrying a root qdisc otto did not create renders `foreign qdisc —
not otto's` instead: `list` reports a foreign tree, but `impair`/`repair`
refuse to mutate **or** clear it — otto only touches trees whose shape it
recognizes as its own — so clear it manually with `tc` if it's expendable.

