# Tunnel identity & discovery

*Reference.*

How a tunnel's id is formed, and how otto finds the live tunnels with no
ledger to read. To list them, see {doc}`list`.

## Tunnel identity

Every tunnel gets an id of the form `tun-<hex>-<port>` — `--hosts
test1@eth2,test2 --port 6001` yields `tun-48d9158aca92-6001`. The port stays
visible in `list`, in `remove <id>`, and in every tagged process's `argv[0]`,
so two tunnels on the same route with different ports are visibly distinct.
Ownership is **not** encoded in the id: `remove --all` reaps every otto tunnel
it finds, whoever created it.

For how the id is derived (a hash of the ordered chain), why the path is
deliberately not normalized, why `--dest` is excluded, and why tunnel ids never
collide with declared `lab.json` link handles, see
{doc}`../../architecture/subsystems/network`.

## Live discovery

`otto tunnel list` finds tunnels by scanning live processes: a portable `ps` on
every `has_bash` host plus a pure parser, with each tagged process's `argv[0]`
self-describing the whole tunnel so any single survivor reconstructs it, and
discovery survives every other chain host being down. The design — and how it
reuses the monitor's `(command, parser)` parser shape — is covered in
{doc}`../../architecture/subsystems/network`; see also
[Custom parsers](../../extend/custom-parsers.md#custom-parsers) in {doc}`../monitor/index` for the
parser contract it is shaped to plug into. Tunnels appear live in the
monitor's topology view, riding the links their path traverses — see
[Topology view](../monitor/dashboard.md#topology-view) in {doc}`../monitor/index`.

### Labs shared by two otto versions

The process tag changed in 0.22: otto 0.22 tags its tunnel processes
`otto-tunnel:v2`, and reads both those and the `otto-tunnel:v1` tags earlier
versions wrote. An otto before 0.22 cannot read `v2` tags, so it does not see
the tunnels 0.22 launched:

- `otto tunnel list` leaves them out;
- `otto tunnel remove` (`<id>` or `--all`) leaves them running;
- `otto tunnel add` does not check them for conflicts.

Upgrade every otto that shares a lab together. Upgrading one first breaks
nothing for it: 0.22 still lists, removes and conflict-checks tunnels an
older otto launched.

